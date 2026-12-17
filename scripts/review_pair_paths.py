"""Independent planar path review of EasyEDA 356A and declared stack thicknesses."""
from collections import defaultdict
from math import dist

from audit_ipc356 import read_ipc, compare, UNIT
from check_copper_connectivity import geometry_dependency
from pcb_study import check, key, num, run


def stack_check(job):
    stack = job["stack"]
    tol = num(stack["toleranceMm"])
    order = stack["layers"]
    check(len(order) in (2, 4, 6, 8) and all(type(x) is int and x > 0 for x in order)
          and len(set(order)) == len(order), "Declare ordered unique copper layers")
    check(len(stack["target"]) == len(stack["editor"]) == 2*len(order)-1,
          "Interleave copper and dielectric layers")
    errors = []
    if order != stack["editorLayers"]:
        errors.append({"code": "copperOrder"})
    for i, ((a, target), (b, actual)) in enumerate(zip(stack["target"], stack["editor"])):
        if abs(num(target, positive=True)-num(actual, positive=True)) > tol+1e-12 or key(a) != key(b):
            errors.append(dict(index=i, target=[a, target], editor=[b, actual]))
    return errors


def graph(layout, net, layer, width, tol, land):
    from shapely.geometry import box, Point, LineString
    from shapely.ops import unary_union
    from shapely.affinity import rotate

    pads, lands, edges, lines = {}, [], defaultdict(dict), []
    check(not any(o["net"] == net for o in layout["vias"]), f"{net} has vias")
    for p in layout["pads"]:
        if p["net"] != net:
            continue
        pin = p["pin"]
        check(pin not in pads and p["layer"] in (0, layer), "Duplicate or other-face pin " + pin)
        x, y = pads[pin] = p["xy"]
        w, h = p["width"]/2, p["height"]/2
        geom = (Point(x, y).buffer(w, quad_segs=64) if not p["layer"] and w == h else
                rotate(box(x-w, y-h, x+w, y+h), p["angle"], origin=(x, y)))
        lands.append(geom)
    check(pads, "Missing physical endpoints " + net)
    widths = set()
    for t in layout["tracks"]:
        if t["net"] != net:
            continue
        check(t["layer"] == layer, "Line on different layer " + net)
        widths.add(t["width"]*UNIT)
        for a, b in zip(t["xy"], t["xy"][1:]):
            check(b not in edges[a], "Duplicated edge " + net)
            edges[a][b] = edges[b][a] = dist(a, b)
            lines.append(LineString([a, b]))
    check(lines and len(lines) == len(edges)-1, "Missing, cyclic or split path " + net)
    # 356A gives sampled vertices. Do not infer an electrical join at unrecorded crossings.
    joined = unary_union(lines)
    check(joined.length >= sum(t.length for t in lines)-1e-6, "Overlapping traces " + net)
    vertices = set(pads.values())
    check(len(vertices) == len(pads) and vertices <= set(edges), "Pad center off graph " + net)
    check({v for v in edges if len(edges[v]) == 1} <= vertices, "Open stub " + net)
    check(len(lines) == len(joined.geoms) if len(lines) > 1 else True,
          "Unrepresented crossing or tee " + net)
    seen = {}
    todo = [next(iter(edges))]
    while todo:
        v = todo.pop()
        if v not in seen:
            seen[v] = True
            todo.extend(edges[v])
    check(len(seen) == len(edges), "Disconnected trace " + net)
    mask = unary_union(lands)

    def path(sequence):
        check(len(set(sequence)) == len(sequence) >= 2 and set(sequence) <= pads.keys(),
              "Ambiguous itinerary for " + net)
        start, end = pads[sequence[0]], pads[sequence[-1]]
        parents, todo = {start: None}, [start]
        while todo:
            v = todo.pop()
            for u in edges[v]:
                if u not in parents:
                    parents[u] = v
                    todo.append(u)
        route = [end]
        while route[-1] != start:
            route.append(parents[route[-1]])
        route.reverse()
        check([p for v in route for p in sequence if pads[p] == v] == sequence,
              "Required pads not on through path in order " + net)
        line = LineString(route)
        check(line.is_simple, "Ambiguous crossing " + net)
        length = line.difference(mask).length if land else line.length
        return length*UNIT, line

    return path, set(pads), sorted(widths), all(abs(w-width) <= tol+1e-12 for w in widths)


def solve(spec, text, job):
    geometry_dependency()
    layout = read_ipc(text)
    pins = compare(spec, layout)
    check(pins["status"] == "PASS", "Resolve IPC pin partition differences first")
    stack_errors = stack_check(job)
    rows, names, violations = [], set(), []
    for pair in job["pairs"]:
        name = key(pair["name"])
        check(name not in names, "Repeated pair ID")
        names.add(name)
        layer = pair["ipcLayer"]
        check(type(layer) is int and 1 <= layer <= len(job["stack"]["layers"]), "Invalid IPC layer")
        limit = num(pair["maxSkewMm"])
        w, tol = num(pair["widthMm"], positive=True), num(pair["widthToleranceMm"])
        mode = pair["measure"]
        check(mode in ("center", "outsidePads"), "Specify measurement convention")
        nets = pair["nets"]
        check(len(nets) == 2 and len(set(nets)) == 2 and set(nets) <= spec["nets"].keys(),
              "Specify two distinct logical nets")
        routes = [graph(layout, pins["renames"].get(n, n), layer, w, tol, mode == "outsidePads")
                  for n in nets]
        touched = [set(), set()]
        for variant, paths in pair["variants"].items():
            check(len(paths) == 2 and all(isinstance(p, list) for p in paths), "Two ordered paths needed")
            measures = []
            for i in range(2):
                touched[i].update(paths[i])
                measures.append(routes[i][0](paths[i]))
            lengths = [m[0] for m in measures]
            skew = abs(lengths[0]-lengths[1])
            gap = measures[0][1].distance(measures[1][1])*UNIT - sum(max(r[2]) for r in routes)/2
            errors = []
            if gap <= 0 or ("minEdgeGapMm" in pair and gap < num(pair["minEdgeGapMm"])-1e-9):
                errors.append("edgeGap")
            if skew > limit+1e-9:
                errors.append("skew")
            if not all(r[3] for r in routes):
                errors.append("width")
            if errors:
                violations.append([name, variant, errors])
            rows.append(dict(name=name, variant=key(variant), measure=mode, paths=paths,
                             lengthsMm=lengths, skewMm=skew, limitMm=limit,
                             minTraceGapLowerBoundMm=gap, gapLimitSupplied="minEdgeGapMm" in pair,
                             widthsMm=[r[2] for r in routes], violations=errors))
        check(touched == [r[1] for r in routes], "Include all physical pad branches " + name)
    check(rows, "No paths")
    return dict(status="FAIL" if violations else "HOLD" if stack_errors else "PASS",
                paths=rows, violations=violations, stackDifferences=stack_errors,
                scope="Specified single-layer 356A path limits and stack only. Coordinates sampled at "
                      "0.00254 mm. Gap uses maximum widths and all fanouts, not nominal coupled spacing. "
                      "Outside-pad mode approximates SMD rectangles and round PTH. "
                      "No reference copper, barrels, impedance or channel compliance established.")


if __name__ == "__main__":
    raise SystemExit(run(__doc__, ("spec", "ipc", "job"), solve))
