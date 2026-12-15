"""Reproducible pad-only trials. Supply one exact upstream Eagle file locally."""

from collections import Counter
from pathlib import Path
import argparse
import hashlib
import math
import re
import sys
import xml.etree.ElementTree as ET

from check_layout import write_report
from check_copper_connectivity import geometry_dependency
from plan_board_routes import REQUEST, GEOMETRY, solve, require

# No upstream designs included. Two distinct revisions, not independent product families.
SOURCES = {
    "a180c356eee83106f7606026c6d7328435b50297": ("BMP280", {"GND", "3.3V", "5.0V"}),
    "d562f51703abefaa66fe5d92005fac4db0fcce42": ("STEMMA-QT", {"GND", "3.3V", "VCC"}),
}


def restriction(pkg, ref, origin):
    """Pinned, centered circles and quarter arcs. Block the entire disk on both faces."""
    items = [p for p in pkg if p.get("layer") in ("41", "42", "43")]
    if not items:
        return []
    radii = []
    for p in items:
        if p.tag == "circle" and float(p.get("x")) == float(p.get("y")) == 0:
            r = float(p.get("radius"))
        else:
            require(p.tag == "wire" and abs(float(p.get("curve"))) == 90, "Unknown restrict geometry")
            a, b = [(float(p.get("x" + i)), float(p.get("y" + i))) for i in ("1", "2")]
            r = math.hypot(*a)
            require(math.hypot(*b) == r and a[0] * b[0] + a[1] * b[1] == 0, "Non-centered restrict arc")
        radii.append(r + float(p.get("width")) / 2)
    return [
        dict(
            id=ref + ":restrict",
            kind="circle",
            x=origin[0],
            y=origin[1],
            diameter=2 * max(radii),
            clearance=0,
        )
    ]


def parse(data):
    geometry_dependency()
    from shapely.geometry import Point, box
    from shapely.affinity import rotate

    blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
    require(blob in SOURCES, "Use the exact documented file. Generic Eagle import is not supported")
    name, fixed = SOURCES[blob]
    root = ET.fromstring(data).find("drawing/board")
    outline = root.findall("plain/wire[@layer='20']")
    # Both pinned shapes have four R2.54 corners. Inscribe the arcs.
    W, H = [max(float(o.get(axis)) for o in outline) for axis in ("x1", "y1")]
    region = box(2.54, 2.54, W - 2.54, H - 2.54).buffer(2.54, quad_segs=64)
    links = {}
    for net in root.findall("signals/signal"):
        for c in net.findall("contactref"):
            key = (c.get("element"), c.get("pad"))
            require(key not in links, "Duplicate pad")
            links[key] = net.get("name")
    packages = {
        (lib.get("name"), p.get("name")): p
        for lib in root.findall("libraries/library")
        for p in lib.findall("packages/package")
    }
    pads = []
    holes = []
    forbidden = []

    def angle(el):
        return int(re.fullmatch("M?R([0-9]+)", el.get("rot", "R0")).group(1))

    def xy(o):
        return [float(o.get(k)) for k in ("x", "y")]

    for el in root.findall("elements/element"):
        ref = el.get("name")
        origin = xy(el)
        pkg = packages[el.get("library"), el.get("package")]
        flipped = "M" in el.get("rot", "")
        forbidden.extend(restriction(pkg, ref, origin))
        for p in pkg:
            if p.tag not in ("pad", "smd"):
                continue
            pin = p.get("name")
            x, y = xy(p)
            a, b = rotate(Point(-x if flipped else x, y), angle(el), origin=(0, 0)).coords[0]
            x, y = origin[0] + a, origin[1] + b
            net = links.pop((ref, pin), None)
            ident = ref + "." + pin
            through = p.tag == "pad"
            if through:
                w = h = float(p.get("diameter"))
                holes.append(
                    dict(
                        id=ident + ":drill",
                        kind="circle",
                        net=net,
                        x=x,
                        y=y,
                        diameter=float(p.get("drill")),
                        plated=True,
                    )
                )
            else:
                w, h = map(float, (p.get("dx"), p.get("dy")))
            pads.append(
                dict(
                    kind="pad",
                    shape="circle" if through else "oval" if p.get("roundness") == "100" else "rect",
                    width=w,
                    height=h,
                    x=x,
                    y=y,
                    componentId=ref,
                    ref=ref,
                    pin=pin,
                    id=ident,
                    net=net,
                    layers=[1, 2] if through else [2 if flipped else 1],
                    rotation=(angle(el) + (-1 if flipped else 1) * angle(p)) % 360,
                )
            )
        # Two arrow-shaped contacts of SJ1 include extra copper. Assign only by
        # positive area with a unique physical pin. The jumper is mirrored.
        from shapely.geometry import Polygon
        from build_ground_plane import shape

        for i, poly in enumerate(pkg.findall("polygon[@layer='1']")):
            vertices = []
            for v in poly:
                require(not v.get("curve"), "Curved pad extension")
                x, y = xy(v)
                a, b = rotate(Point(-x if flipped else x, y), angle(el), origin=(0, 0)).coords[0]
                vertices.append((origin[0] + a, origin[1] + b))
            surface = Polygon(vertices).buffer(
                float(poly.get("width")) / 2 / math.cos(math.pi / 256), quad_segs=64
            )
            matches = [
                o
                for o in pads
                if o.get("ref") == ref
                and o["kind"] == "pad"
                and shape(o).intersection(surface).area > 1e-8
            ]
            require(len(matches) == 1 and not surface.interiors, "Ambiguous extended pad")
            owner = matches[0]
            pads.append(
                dict(
                    kind="polygon",
                    id=ref + ":copper:" + str(i),
                    net=owner["net"],
                    layers=owner["layers"],
                    fixedExtensionOf=owner["id"],
                    points=[list(p) for p in surface.exterior.coords],
                )
            )
    require(not links and len(forbidden) == 4, "Missing terminals or restrictions")
    for i, h in enumerate(root.findall("plain/hole")):
        x, y = xy(h)
        holes.append(
            dict(
                id=f"NPTH{i}",
                kind="circle",
                x=x,
                y=y,
                diameter=float(h.get("drill")),
                plated=False,
                net=None,
            )
        )
    board = dict(
        schema=GEOMETRY,
        unit="mm",
        copperLayers=[1, 2],
        copper=pads,
        holes=holes,
        board=[list(pt) for pt in region.exterior.coords],
        pcbUuid=name,
        sourceRevision=hashlib.sha256(data).hexdigest(),
        planningOnly=True,
    )
    names = {p["net"] or "NC" for p in pads + holes}
    widths = {k: 0.254 for k in sorted(names - fixed - {"NC"})}
    rules = dict(
        allowVias=True,
        grid=0.127,
        edgeClearance=0.254,
        viaDiameter=0.91,
        viaHole=0.5,
        viaCost=3.0,
        viaDrillToSmdClearance=0.2032,
        viaHoleToHoleClearance=0.2032,
        npthClearance=0.2032,
        keepouts=forbidden,
        clearanceByNet={k: 0.2032 for k in sorted(names)},
        maxExpanded=4000,
    )
    req = dict(
        schema=REQUEST,
        pcbUuid=name,
        sourceRevision=board["sourceRevision"],
        widths=widths,
        protectedNets=sorted(fixed),
        rules=rules,
        maxPasses=3,
        maxAttempts=128,
        maxExpandedTotal=100000,
        maxViasPerConnection=2,
        viaProbeCost=0.254,
    )
    return board, req


def baseline(data, selected):
    root = ET.fromstring(data).find("drawing/board")
    result = {}
    for net in root.findall("signals/signal"):
        n = net.get("name")
        if n not in selected:
            continue
        segments = net.findall("wire")
        require(all(not s.get("curve") for s in segments), "Arc not supported for length")
        result[n] = dict(
            lengthMm=sum(
                math.hypot(
                    float(s.get("x1")) - float(s.get("x2")), float(s.get("y1")) - float(s.get("y2"))
                )
                for s in segments
            ),
            vias=len(net.findall("via")),
            widthsMm=sorted({float(s.get("width")) for s in segments}),
        )
    return result


def hide_positions(b, r, seed):
    from collections import defaultdict
    from shapely.ops import unary_union
    from shapely.geometry import box, Polygon
    from shapely.affinity import translate
    from random import Random
    from build_ground_plane import shape
    from anneal_board_placement import INPUT

    require(b["pcbUuid"] == "BMP280", "Hidden placement exercise only covers the original BMP280")
    families = defaultdict(list)
    for p in b["copper"]:
        families[p["ref"]].append(p)
    bodies = {}
    mobile = {}
    for name, parts in families.items():
        # Pad envelopes only. No claim of enclosure clearance.
        bounds = list(unary_union([shape(p) for p in parts]).bounds)
        x1, y1, x2, y2 = bounds
        x, y = (x1 + x2) / 2, (y1 + y2) / 2
        movable = name in ["R1", "R2", "R4", "R7", "R8", "D2"]
        bodies[name] = dict(origin=[x, y], body=bounds, locked=not movable, layers=parts[0]["layers"])
        if movable:
            mobile[name] = dict(bounds=[2, 4, 16, 14], angles=[0, 90, 180, 270], pitch=1.0)
    r["protectedNets"] = ["GND"]
    req = dict(
        schema=INPUT,
        routing=r,
        components=bodies,
        movable=mobile,
        deferredNets=["3.3V", "5.0V"],
        bodyGapMm=0.06,
        keepouts=[],
        limits=[],
        seed=seed,
        iterations=1300,
        shortlist=4,
        cellMm=1.5,
        congestionWeight=0.1,
    )
    rng = Random(seed)
    components = req["components"]
    ids = sorted(req["movable"])
    frozen = [box(*o["body"]) for n, o in components.items() if n not in ids]
    # Erase the six independent positions. Retain package-relative pads and original facing.
    relative = {}
    for n in ids:
        o = components[n]
        u, v = o["origin"]
        for p in b["copper"]:
            if p["ref"] == n:
                p["x"] -= u
                p["y"] -= v
        relative[n] = translate(box(*o["body"]), -u, -v)
        del o["origin"], o["body"]
    for n in sorted(ids, key=lambda k: -relative[k].area):
        options = [(x, y) for x in range(2, 17) for y in range(4, 15)]
        rng.shuffle(options)
        for x, y in options:
            body = translate(relative[n], x, y)
            if Polygon(b["board"]).buffer(-0.254).covers(body) and all(
                body.distance(other) > 0.35 for other in frozen
            ):
                frozen.append(body)
                components[n].update(origin=[x, y], body=list(body.bounds))
                for p in b["copper"]:
                    if p["ref"] == n:
                        p["x"] += x
                        p["y"] += y
                break
        else:
            raise ValueError(n)
    req.update(seed=seed, iterations=5000, shortlist=5)
    req["routing"].update(maxExpandedTotal=35000)
    return b, req


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("brd", type=Path)
    ap.add_argument("--adaptive",action="store_true")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument(
        "--hide-placement", type=int, metavar="SEED", help="Reseed six positions on original BMP280 only"
    )
    ap.add_argument(
        "--margin-mm", type=float, default=0, help="Add extra clearance over the experimental minima"
    )
    ap.add_argument(
        "--polish-attempts", type=int, default=0, help="Limit additional via-removal attempts"
    )
    args = ap.parse_args()
    require(not args.out.exists() and not args.out.is_symlink(), "Choose a new report file")
    data = args.brd.read_bytes()
    board, req = parse(data)
    req.update(reserveMarginMm=args.margin_mm, polishAttempts=args.polish_attempts)
    if args.adaptive:
        req["adaptive"]=True
    selected = req["widths"]
    if args.hide_placement is None:
        plan = solve(board, req)
        scope = "Fixed pad fixture."
    else:
        from anneal_board_placement import solve as place

        board, req = hide_positions(board, req, args.hide_placement)
        plan = place(board, req)
        scope = "Six positions hidden. Facing retained. Pad envelopes only. Not a clearance check of physical housings."

    require(
        args.brd.read_bytes() == data and not args.out.exists() and not args.out.is_symlink(),
        "Input changed or output exists",
    )
    report = dict(
        schema="easyeda-sensor-benchmark/v1",
        board=board["pcbUuid"],
        sourceRevision=board["sourceRevision"],
        request=req,
        plan=plan,
        original=baseline(data, selected),
        scope=scope
        + " Original routes, pours and power distribution excluded. Not an electrical comparison or a replacement design.",
    )
    write_report(args.out, report, [args.brd])
    print(plan["status"], plan.get("bestCompletedNets", plan.get("selected")))
    return 0 if plan["status"] == "CANDIDATE" else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        print("ERROR", exc, file=sys.stderr)
        sys.exit(2)
