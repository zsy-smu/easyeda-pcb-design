"""Pinned EAGLE test fixtures. Generate pad-only trials without consulting author routes."""

import argparse, hashlib, json, math, re, sys, time
from pathlib import Path
from collections import defaultdict
from xml.etree import ElementTree as ET
from plan_board_routes import GEOMETRY, REQUEST, solve, require, replay
from check_layout import write_report
from check_copper_connectivity import geometry_dependency
from build_ground_plane import shape

CASES = json.loads((Path(__file__).resolve().parents[1] / "assets" / "board-corpus.json").read_bytes())


def points(item):
    return (float(item.get("x")), float(item.get("y")))


def angle(o):
    return float(re.fullmatch(r"S?M?R([0-9.]+)", o.get("rot", "R0")).group(1))


def transform(el, pt):
    if el is None:
        return pt
    x, y = pt
    a = math.radians(angle(el))
    u, v = points(el)
    factor = -1 if "M" in el.get("rot", "") else 1
    return (
        round(u + factor * (math.cos(a) * x - math.sin(a) * y), 8),
        round(v + math.sin(a) * x + math.cos(a) * y, 8),
    )


def arc(a, b, degrees):
    if not degrees:
        return [a, b]
    sweep = math.radians(degrees)
    tangent = 2 * math.tan(sweep / 2)
    x, y = (a[0] + b[0]) / 2 - (b[1] - a[1]) / tangent, (a[1] + b[1]) / 2 + (b[0] - a[0]) / tangent
    theta = math.atan2(a[1] - y, a[0] - x)
    r = math.hypot(a[0] - x, a[1] - y)
    count = max(4, math.ceil(abs(sweep) / 0.035))
    return (
        [a]
        + [
            (x + r * math.cos(theta + i * sweep / count), y + r * math.sin(theta + i * sweep / count))
            for i in range(1, count)
        ]
        + [b]
    )


def wire(o):
    a, b = [tuple(float(o.get(key + i)) for key in "xy") for i in "12"]
    return arc(a, b, float(o.get("curve", 0)))


def dim(x):
    if x.endswith("mil"):
        return float(x[:-3]) * 0.0254
    return float(x.removesuffix("mm"))


def projection(o, el):
    from shapely.geometry import Polygon, LineString, Point, box
    from shapely.affinity import rotate

    radius = float(o.get("width", 0)) / 2
    if o.tag == "wire":
        g = LineString([transform(el, p) for p in wire(o)])
        radius += 0.002
    elif o.tag == "circle":
        g = Point(transform(el, points(o)))
        radius += float(o.get("radius"))
    elif o.tag == "rectangle":
        coords = [float(o.get(k)) for k in ("x1", "y1", "x2", "y2")]
        g = Polygon([transform(el, p) for p in rotate(box(*coords), angle(o)).exterior.coords])
    elif o.tag == "polygon":
        vertices = list(o.findall("vertex"))
        path = []
        for p, q in zip(vertices, vertices[1:] + vertices[:1]):
            path.extend(arc(points(p), points(q), float(p.get("curve", 0)))[:-1])
        if any(p.get("curve") for p in vertices):
            radius += 0.003
        g = Polygon([transform(el, pt) for pt in path])
    else:
        raise ValueError("Unsupported area " + o.tag)
    require(g.is_valid, "Bad source area")
    if radius:
        g = g.buffer(radius / math.cos(math.pi / 128), quad_segs=32)
    return g


def normalize(key, raw):
    geometry_dependency()
    from shapely.geometry import LineString, Polygon
    from shapely.ops import polygonize, unary_union

    meta = CASES[key]
    revision = hashlib.sha256(raw).hexdigest()
    require(revision == meta["sha256"], "File differs from corpus fixture")
    root = ET.fromstring(raw).find("drawing/board")
    params = {o.get("name"): o.get("value") for o in root.findall("designrules/param")}
    require(params["layerSetup"] == "(1*16)", "Only pinned outer stack")
    plain = root.find("plain")
    sides = [LineString(wire(o)) for o in plain.findall("wire[@layer='20']")]
    loops = list(polygonize(sides))
    require(len(loops) == 1 and not loops[0].interiors, "Unclosed outline or cutouts")
    require(
        all(loops[0].boundary.covers(g) or loops[0].disjoint(g) for g in sides),
        "Unaccounted outline cut",
    )
    area = loops[0].buffer(-0.002)
    require(
        area.geom_type == "Polygon" and not area.is_empty and not area.interiors, "Bad board boundary"
    )
    targets = meta["nets"]
    links = {}
    for group in root.findall("signals/signal"):
        for ref in group.findall("contactref"):
            pair = ref.get("element"), ref.get("pad")
            require(pair not in links or links[pair] == group.get("name"), "Conflicting contact")
            links[pair] = group.get("name")
    libs = {
        (lib.get("name"), p.get("name")): p
        for lib in root.findall("libraries/library")
        for p in lib.findall("packages/package")
    }
    pads = []
    holes = []
    restrictions = []
    fixed = []
    counts = defaultdict(int)
    elements = list(root.find("elements"))
    for el in [None] + elements:
        ref = el.get("name") if el is not None else "plain"
        pkg = libs[el.get("library"), el.get("package")] if el is not None else plain
        mirror = el is not None and "M" in el.get("rot", "")
        local = []
        for i, p in enumerate(pkg):
            if p.tag not in ("smd", "pad", "hole"):
                continue
            x, y = transform(el, points(p))
            if p.tag == "hole":
                holes.append(
                    dict(
                        id=ref + ":npth" + str(i),
                        kind="circle",
                        net=None,
                        x=x,
                        y=y,
                        plated=False,
                        diameter=float(p.get("drill")),
                    )
                )
                continue
            pin = p.get("name")
            name = links.pop((ref, pin), None)
            ident = ref + "." + pin
            face = 1 if p.get("layer") == "1" else 2
            a = (-1 if mirror else 1) * (angle(el) + angle(p))
            if p.tag == "pad":
                drill = float(p.get("drill"))
                ann = max(
                    dim(params["rlMinPadTop"]),
                    min(dim(params["rlMaxPadTop"]), drill * float(params["rvPadTop"])),
                )
                d = max(float(p.get("diameter", 0)), drill + 2 * ann)
                k = p.get("shape", "round")
                require(k in ("round", "square", "octagon", "long", "offset"), "Unknown through-pad")
                w = h = d
                if k in ("long", "offset"):
                    # Symmetric envelope fixed at drill center. Offset growth is one-sided.
                    scale = float(params["psElongation" + k.title()]) / 100
                    w = d * (1 + scale * (2 if k == "offset" else 1))
                form = "circle" if k == "round" else "rect"
                holes.append(
                    dict(
                        id=ident + ":drill",
                        kind="circle",
                        net=name,
                        x=x,
                        y=y,
                        diameter=drill,
                        plated=True,
                    )
                )
                layers = [1, 2]
            else:
                require(p.get("layer") in ("1", "16"), "Invalid SMD layer")
                w, h = float(p.get("dx")), float(p.get("dy"))
                layers = [3 - face if mirror else face]
                form = "oval" if p.get("roundness") == "100" else "rect"
            local.append(
                dict(
                    kind="pad",
                    id=ident,
                    x=x,
                    y=y,
                    width=w,
                    height=h,
                    rotation=a % 360,
                    net=name,
                    ref=ref,
                    componentId=ref,
                    pin=pin,
                    shape=form,
                    layers=layers,
                )
            )
        pads.extend(local)
        groups = defaultdict(list)
        for i, p in enumerate(pkg):
            layer = p.get("layer")
            if layer not in ("1", "16", "20", "41", "42", "43", "46") or p.tag in ("smd", "dimension"):
                continue
            if el is None and layer == "20":
                require(p.tag == "wire", "Unknown dimension object")
                continue
            g = projection(p, el)
            counts[layer] += 1
            if layer in ("1", "16"):
                f = 1 if layer == "1" else 2
                if mirror:
                    f = 3 - f
                owners = [a for a in local if f in a["layers"] and g.intersection(shape(a)).area > 1e-8]
                owner = owners[0] if len(owners) == 1 else None
                fixed.append(
                    dict(
                        id=ref + ":extension" + str(i),
                        kind="polygon",
                        net=owner["net"] if owner else None,
                        layers=[f],
                        fixedExtensionOf=owner["id"] if owner else None,
                        points=[list(x) for x in g.exterior.coords],
                    )
                )
            else:
                groups[layer].append(g)
        for layer, polys in groups.items():
            # Copper, via and milling exclusions conservatively apply on both faces.
            union = unary_union(polys)
            for i, piece in enumerate(getattr(union, "geoms", [union])):
                require(piece.geom_type == "Polygon", "Bad restriction")
                restrictions.append(
                    dict(
                        kind="polygon",
                        points=[list(x) for x in piece.exterior.coords],
                        id=f"{ref}:L{layer}-{i}",
                        clearance=0,
                    )
                )
    require(not links, "Unmapped pins")
    allnets = {o["net"] for o in pads if o["net"]}
    require(set(targets) <= allnets, "Missing declared group")
    board = dict(
        schema=GEOMETRY,
        pcbUuid=key,
        sourceRevision=revision,
        unit="mm",
        copperLayers=[1, 2],
        board=[list(p) for p in area.exterior.coords],
        copper=pads + fixed,
        holes=holes,
        planningOnly=True,
    )
    distance = max(
        dim(params[k])
        for k in ("mdWireWire", "mdWirePad", "mdWireVia", "mdPadVia", "mdSmdVia", "mdViaVia", "mdDrill")
    )
    rules = dict(
        grid=0.2,
        allowVias=True,
        edgeClearance=dim(params["mdCopperDimension"]),
        clearanceByNet={n: distance for n in sorted(allnets | {"NC"})},
        viaDiameter=0.7,
        viaHole=0.3,
        viaCost=2.5,
        viaDrillToSmdClearance=distance,
        viaHoleToHoleClearance=distance,
        npthClearance=distance,
        keepouts=restrictions,
        maxExpanded=3000,
    )
    request = dict(
        schema=REQUEST,
        pcbUuid=key,
        sourceRevision=revision,
        protectedNets=sorted(allnets - set(targets)),
        widths={n: 0.2 for n in targets},
        rules=rules,
        maxPasses=3,
        maxAttempts=96,
        maxExpandedTotal=24000,
        maxViasPerConnection=2,
        viaProbeCost=0.6,
    )
    return (
        board,
        request,
        dict(
            componentCount=len(elements),
            physicalPads=len(pads),
            protectedCount=len(allnets) - len(targets),
            holes=len(holes),
            restrictionShapes=dict(counts),
            fixedPolygons=len(fixed),
            requestedPads=sum(o["net"] in targets for o in pads),
        ),
    )


def author(raw, b, r):
    """Called after the last search. Length is centerline length, including within pads."""
    from shapely.geometry import Point

    targets = r["widths"]
    data = {}
    for sig in ET.fromstring(raw).findall("drawing/board/signals/signal"):
        name = sig.get("name")
        if name not in targets:
            continue
        segments = [a for a in sig.findall("wire") if a.get("layer") in ("1", "16")]
        endpoints = defaultdict(list)
        total = 0
        for a in segments:
            path = wire(a)
            total += sum(math.dist(x, y) for x, y in zip(path, path[1:]))
            endpoints[int(a.get("layer")) // 16 + 1].extend([Point(path[0]), Point(path[-1])])
        ps = [p for p in b["copper"] if p["kind"] == "pad" and p["net"] == name]
        missed = [
            p["id"]
            for p in ps
            if not any(shape(p).distance(q) < 1e-4 for f in p["layers"] for q in endpoints[f])
        ]
        data[name] = dict(
            lengthMm=total,
            vias=len(sig.findall("via")),
            widths=sorted({float(o.get("width")) for o in segments}),
            pads=len(ps),
            unmatched=missed,
            polygons=len(sig.findall("polygon")),
        )
    require(set(data) == set(targets), "Author comparison missing net")
    return dict(
        nets=data,
        lengthMm=sum(v["lengthMm"] for v in data.values()),
        vias=sum(v["vias"] for v in data.values()),
    )


def artwork(root):
    """Conservative 2-D package graphics bounds, including padless artwork."""
    libs = {
        (lib.get("name"), pkg.get("name")): pkg
        for lib in root.findall("libraries/library")
        for pkg in lib.findall("packages/package")
    }
    result = {}
    for el in root.findall("elements/element"):
        boxes = []
        for g in libs[el.get("library"), el.get("package")]:
            if g.get("layer") not in ("21", "22", "51", "52") or g.tag == "text":
                continue
            if g.tag == "rectangle" and not g.get("rot"):
                xs, ys = zip(
                    *(
                        transform(el, (float(g.get(i)), float(g.get(j))))
                        for i in ("x1", "x2")
                        for j in ("y1", "y2")
                    )
                )
                boxes.append((min(xs), min(ys), max(xs), max(ys)))
            else:
                boxes.append(projection(g, el).bounds)
        if boxes:
            x, y, u, v = zip(*boxes)
            result[el.get("name")] = [min(x), min(y), max(u), max(v)]
    return result


def hidden(raw, b, r, seed):
    """Partial reseed of R components with no attached geometry. Keep orientation and netlist."""
    from shapely.ops import unary_union
    from shapely.geometry import Polygon
    from anneal_board_placement import INPUT

    require(all(p["kind"] == "pad" for p in b["copper"]), "Placement excludes polygon footprints")
    root = ET.fromstring(raw).find("drawing/board")
    by = defaultdict(list)
    for p in b["copper"]:
        by[p["componentId"]].append(p)
    elements = {el.get("name"): el for el in root.findall("elements/element")}

    def eligible(k):
        el = elements[k]
        return (
            re.fullmatch(r"R[0-9]+", k)
            and el.get("locked", "no") == "no"
            and len(by[k]) <= 8
            and len({tuple(p["layers"]) for p in by[k]}) == 1
            and len(by[k][0]["layers"]) == 1
            and not any(o["id"].startswith(k + ":") for o in b["holes"] + r["rules"]["keepouts"])
            and any(p["net"] in r["widths"] for p in by[k])
        )

    mobile = sorted(k for k in by if eligible(k))[:2]
    require(mobile, "No eligible SMD resistor group")
    envelopes = artwork(root)
    deferred = sorted({p["net"] for k in mobile for p in by[k] if p["net"] in r["protectedNets"]})
    route = dict(r, protectedNets=sorted(set(r["protectedNets"]) - set(deferred)))
    area = Polygon(b["board"])
    bounds = list(area.bounds)
    x0, y0, x1, y1 = bounds
    pitch = max(0.5, max(x1 - x0, y1 - y0) / 70)
    # Identical seed position on purpose. No original translation in the search.
    parts = {}
    pads = []
    groups = []
    for k, ps in by.items():
        u, v = points(elements[k])
        x, y = ((x0 + x1) / 2, (y0 + y1) / 2) if k in mobile else (u, v)
        shifted = [dict(p, x=round(p["x"] - u + x, 8), y=round(p["y"] - v + y, 8)) for p in ps]
        pads.extend(shifted)
        body = list(unary_union([shape(p) for p in shifted]).bounds)
        if k in envelopes:
            a, c, d, e = envelopes[k]
            body = [
                min(body[0], a + x - u),
                min(body[1], c + y - v),
                max(body[2], d + x - u),
                max(body[3], e + y - v),
            ]
        parts[k] = dict(
            body=body,
            origin=[x, y],
            layers=sorted({l for p in ps for l in p["layers"]}),
            locked=k not in mobile,
        )
        if k not in mobile:
            continue
        for p in ps:
            accessory = (
                p["net"] in deferred
                and p["net"].startswith("N$")
                and sum(q["net"] == p["net"] for q in b["copper"]) == 2
            )
            if p["net"] not in r["widths"] and not accessory:
                continue
            anchors = [q for q in b["copper"] if q["net"] == p["net"] and q["componentId"] not in mobile]
            if not anchors:
                continue
            anchor = min(anchors, key=lambda q: (-len(by[q["componentId"]]), q["id"]))
            groups.append(
                dict(
                    role="local",
                    anchor=anchor["id"],
                    members=[p["id"]],
                    maxMm=5.0 if accessory else math.hypot(x1 - x0, y1 - y0),
                    weight=1.0 if accessory else 0.5,
                )
            )
    experiment = dict(
        schema=INPUT,
        components=parts,
        seed=seed,
        iterations=220,
        shortlist=3,
        cellMm=1,
        congestionWeight=0.15,
        movable={k: dict(bounds=bounds, angles=[0], pitch=pitch) for k in mobile},
        keepouts=[box for k, box in envelopes.items() if k not in by],
        limits=[],
        bodyGapMm=0.15,
        deferredNets=deferred,
        routing=route,
        functionalGroups=groups,
    )
    return dict(b, copper=pads), experiment


def castel_pairs(root, b, r):
    packages = {
        (lib.get("name"), pkg.get("name")): pkg
        for lib in root.findall("libraries/library")
        for pkg in lib.findall("packages/package")
    }
    ids = {p["id"] for p in b["copper"] if p["kind"] == "pad" and p["net"] in r["widths"]}
    pairs = []
    for el in root.findall("elements/element"):
        if el.get("package") != "1X07_CASTEL":
            continue
        pkg = packages[el.get("library"), el.get("package")]
        for pad in pkg.findall("pad"):
            pin = pad.get("name")
            member = el.get("name") + "." + pin
            if not pin.endswith("C") or member not in ids:
                continue
            anchor = pkg.find("pad[@name='" + pin[:-1] + "']")
            require(
                anchor is not None
                and pad.get("shape") == "long"
                and anchor.get("shape", "round") == "round",
                "Unsupported castellation",
            )
            diameter = min(float(q.get("diameter")) for q in (anchor, pad))
            pairs.append(dict(anchor=member[:-1], member=member, innerDiscMm=diameter))
    require(pairs, "No declared castellation pair")
    return pairs


def benchmark(key, raw, *, adaptive=True, seed=None, contacts=False, extended=False,
              strategy=None, site_budget=None, preserve_baseline=False):
    require(seed is not None or (site_budget is None and not preserve_baseline),
            "Site search requires --hide-placement")
    require(not preserve_baseline or site_budget is not None, "Specify --site-budget")
    b, r, m = normalize(key, raw)
    if adaptive:
        r["adaptive"] = True
    if strategy is not None:
        require(adaptive, "Select an adaptive strategy without --baseline")
        r["twoLayerStrategy"] = strategy
    if contacts:
        require(adaptive and seed is None, "Use fixed adaptive routing for contacts")
        r["fixedPadContacts"] = castel_pairs(ET.fromstring(raw).find("drawing/board"), b, r)
    if extended:
        r.update(maxExpandedTotal=160000, maxAttempts=192, maxPasses=6)
        r["rules"]["maxExpanded"] = 12000
    if seed is None:
        req = r
        plan = solve(b, req)
        if plan["connections"]:
            require(replay(b, r, plan["connections"]) == plan["metrics"], "Replay mismatch")
    else:
        from anneal_board_placement import solve as place

        trial, req = hidden(raw, b, r, seed)
        if site_budget is not None:
            req.update(siteBudget=site_budget, preserveBaseline=preserve_baseline)
        plan = place(trial, req)
    original = author(raw, b, r)
    require(
        not any(v["unmatched"] for v in original["nets"].values()), "Review author endpoint registration"
    )
    return dict(
        schema="easyeda-corpus-benchmark/v1",
        key=key,
        fixture=CASES[key],
        geometry=m,
        request=req,
        plan=plan,
        original=original,
        scope="Offline ordinary subset. Original traces, pours and vias hidden. Optional partial resistor reseed uses pads and non-text layer 21/22/51/52 graphics, not measured mechanical bodies. No native DRC, impedance or electrical sign-off.",
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("key", choices=sorted(CASES))
    ap.add_argument("brd", type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--hide-placement", type=int, metavar="SEED")
    ap.add_argument("--baseline", action="store_true")
    ap.add_argument("--two-layer-strategy", choices=("pin-first", "pin-pair"))
    ap.add_argument("--site-budget", type=int, help="Pose screening limit for hidden placement")
    ap.add_argument("--preserve-baseline", action="store_true",
                    help="Run a second placement pool and guard the original route metrics")
    ap.add_argument(
        "--edge-contacts", action="store_true", help="Post-hoc check for overlapping CASTEL pads"
    )
    ap.add_argument("--extended", action="store_true", help="Separate 160000-node experiment")
    args = ap.parse_args()
    try:

        def fresh():
            require(not args.out.is_symlink() and not args.out.exists(), "Choose a new output path")

        fresh()
        raw = args.brd.read_bytes()
        data = benchmark(
            args.key,
            raw,
            adaptive=not args.baseline,
            seed=args.hide_placement,
            contacts=args.edge_contacts,
            extended=args.extended,
            strategy=args.two_layer_strategy,
            site_budget=args.site_budget,
            preserve_baseline=args.preserve_baseline,
        )
        require(args.brd.read_bytes() == raw, "Input changed")
        fresh()
        write_report(args.out, data, [args.brd])
        print(args.key, data["plan"]["status"])
        return int(data["plan"]["status"] != "CANDIDATE")
    except (ValueError, TypeError, KeyError, OSError, IndexError, OverflowError, AttributeError) as exc:
        print("ERROR", exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
