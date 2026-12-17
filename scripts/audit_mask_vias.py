"""Audit actual mask openings, drill proximity and per-pad via process exceptions."""
from pcb_study import check, key, num, run
from build_ground_plane import polygon, shape
from check_copper_connectivity import geometry_dependency, render_gerber
from check_manufacturing import parse_gerber


def gerber(raw, face=None):
    """Strict positive mask subset. Composite linear regions before measuring webs."""
    text = raw.decode("utf-8-sig")
    data = parse_gerber(text)
    if data["fileFunction"] and face:
        check(data["fileFunction"].split(",")[:2] == ["Soldermask",face], "Unexpected Gerber function/side")
    check(data["ended"] and data["unit"] == "mm" and not any(data[k] for k in
          ("unknown", "macros")), "Need flattened mask geometry for this file")
    if data["paths"] or data["regions"]:
        from shapely import get_parts
        g, _ = render_gerber(text)
        parts = get_parts(g)
        check(len(parts) and all(p.geom_type == "Polygon" and p.is_valid for p in parts), "Empty or invalid mask")
        return [dict(kind="polygon", points=list(p.exterior.coords), voids=[list(r.coords) for r in p.interiors])
                for p in parts]
    out = []
    for rec in data["flashRecords"]:
        ap = data["apertures"][rec["aperture"]]
        kind = {"C": "circle", "R": "rect", "O": "oval"}[ap["shape"]]
        dims = [float(x) for x in ap["parameters"].split("X")]
        check(len(dims) == (1 if kind == "circle" else 2) and rec["polarity"] == "dark",
              "Unsupported polarity or aperture")
        x, y = rec["point"]
        out.append(dict(x=x, y=y, width=dims[0], height=dims[-1], kind="pad", shape=kind))
    return out


def solve(board, job, top=None, bottom=None):
    geometry_dependency()
    from shapely import STRtree, union_all
    check(board["unit"] == "mm" and job["schema"] == "easyeda-mask-vias/v1" and
          key(job["sourceRevision"]) == board["sourceRevision"] and key(job["pcbUuid"]) == board["pcbUuid"],
          "Wrong geometry/revision")
    edge, web, drill_gap, expansion, excess = [num(job[k]) for k in
        ("edgeMm", "minWebMm", "drillToPadMm", "minExpansionMm", "maxExpansionMm")]
    check(expansion <= excess and type(job["tentVias"]) is bool, "Expansion/tenting")
    region = polygon(board["board"])
    pads = {key(c["id"]): c for c in board["copper"] if c["kind"] == "pad"}
    check(len(pads) == sum(c["kind"] == "pad" for c in board["copper"]) and pads, "Pad inventory")
    holes = {key(h["id"]): h for h in board["holes"]}
    check(len(holes) == len(board["holes"]), "Drill inventory")
    if top is not None:
        check("openings" not in job, "Ambiguous opening source")
        op = {"1": gerber(top, "Top"), "2": gerber(bottom, "Bot")}
    else:
        op = job["openings"]
    check(set(op) == {"1", "2"}, "Both mask sides required")
    exceptions = {}
    for row in job["filledCapped"]:
        pair = (row["drill"], row["pad"])
        check(pair not in exceptions and row["process"] == "filled-capped" and key(row["evidence"])
              and key(row["approval"]) and row["net"] == pads[pair[1]]["net"] == holes[pair[0]]["net"]
              and holes[pair[0]]["plated"] is True and key(row["net"]) not in ("NC", "N/C"),
              "Invalid or duplicate scoped exception")
        exceptions[pair] = row
    failed, review, used = [], [], set()
    vias = {c["id"]+":drill": c for c in board["copper"] if c["kind"] == "circle"}
    pad_shapes = {i: shape(p) for i,p in pads.items()}
    ids = list(pads)
    near = STRtree(list(pad_shapes.values()))
    for ident, h in holes.items():
        g = shape(h)
        if not region.covers(g) or region.boundary.distance(g) < edge-1e-8:
            failed.append(dict(code="drillEdge", drill=ident))
        if ident in vias:
            v = vias[ident]
            check(h["plated"] is True and h["net"] == v["net"] and shape(v).covers(g),
                  "Unverified via registration")
        elif h["plated"] and not any(i+":drill" == ident and len(p["layers"]) > 1 and
                                     p["net"] == h["net"] and shape(p).covers(g) for i, p in pads.items()):
            review.append(dict(code="unknownPlatedHole", drill=ident))
        for idx in sorted(near.query(g.buffer(drill_gap+1e-8).envelope)):
            i = ids[idx]
            p = pads[i]
            if len(p["layers"]) > 1 and i+":drill" == ident:
                continue
            d = g.distance(pad_shapes[i])
            if d > 0 and d+1e-8 >= drill_gap:
                continue
            if (ident, i) in exceptions and ident in vias and shape(p).covers(g):
                used.add((ident, i))
            else:
                failed.append(dict(code="viaInPad" if d == 0 and ident in vias else "holePadGap",
                                   drill=ident, pad=i, gapMm=d))
    check(used == set(exceptions), "Unused or unverified process exception")
    for side in (1, 2):
        openings = [shape(a) for a in op[str(side)]]
        mask = union_all(openings)
        coverage = mask.buffer(1e-7)
        visible = [(i, pad_shapes[i]) for i, p in pads.items() if side in p["layers"]]
        check(all(set(p["layers"]) & {1, 2} for p in pads.values()), "Unmapped pad layer")
        tree = STRtree(openings)
        for n, g in enumerate(openings):
            if not region.covers(g) or region.boundary.distance(g) < edge-1e-8:
                failed.append(dict(code="maskEdge", layer=side, opening=n))
            for m in tree.query(g.buffer(web+1e-8).envelope):
                if m > n and (g.intersects(openings[m]) or g.distance(openings[m]) < web-1e-8):
                    failed.append(dict(code="web", layer=side, openings=[n, int(m)]))
        exposed = {}
        for i, g in visible:
            if not coverage.covers(g.buffer(expansion) if expansion else g):
                failed.append(dict(code="padCovered", layer=side, pad=i))
            for m in tree.query(g, predicate="intersects"):
                if int(m) in exposed:
                    failed.append(dict(code="sharedOpening", layer=side, pads=[exposed[int(m)], i]))
                exposed[int(m)] = i
                if not g.buffer(excess+1e-7, quad_segs=128).covers(openings[m]):
                    review.append(dict(code="overOpening", layer=side, pad=i))
        for m in set(range(len(openings)))-set(exposed):
            review.append(dict(code="unassignedOpening", layer=side, opening=m))
        for ident, via in vias.items():
            check(ident in holes, "Missing via drill")
            if job["tentVias"] and shape(holes[ident]).intersects(mask) and not any(
                    d == ident and side in pads[i]["layers"] for d, i in used):
                failed.append(dict(code="exposedBore", layer=side, drill=ident))
    return dict(status="FAIL" if failed else "HOLD" if review else "PASS", errors=failed,
                review=review, applied=[exceptions[k] for k in sorted(used)],
                scope="Conventional fully exposed pads. Verify intentional mask-defined lands, slots, "
                      "fabricator expansion, exceptions and final CAM registration independently.")


if __name__ == "__main__":
    import sys
    cam = sys.argv[1:2] == ["--gerber"]
    if cam:
        sys.argv.pop(1)
    raise SystemExit(run(__doc__, ("board", "job")+(("top", "bottom") if cam else ()), solve,
                         binary=("top", "bottom")))
