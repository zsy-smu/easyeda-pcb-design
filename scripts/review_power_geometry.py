"""Trace declared power and return pairs, check terminal envelopes and noise spacing."""

import heapq
import math
import sys
from collections import defaultdict

from build_ground_plane import shape
from plan_local_route import core
from check_copper_connectivity import geometry_dependency, number
from export_epro_geometry import SCHEMA as GEOMETRY
from plan_negotiated_routes import require
from plan_board_routes import execute

INPUT = "easyeda-power-geometry-input/v1"


def copper_graph(board):
    """Only a matching plated hole can connect the two faces."""
    from shapely.strtree import STRtree
    from shapely.ops import unary_union

    materials = {}
    links = defaultdict(set)
    holes = {h["id"]: h for h in board["holes"]}
    require(len(holes) == len(board["holes"]), "Duplicate drill identity")
    voids = unary_union([shape(h) for h in holes.values()])
    for item in board["copper"]:
        idx = item["id"]
        if not item["net"]:
            continue
        material = shape(item)
        if item.get("geometryTolerance", 0):
            material = material.buffer(-number(item["geometryTolerance"], True))
        remaining = material.difference(voids)
        require(
            remaining.geom_type in ("Polygon", "MultiPolygon") and not remaining.is_empty,
            "Copper removed by drilling",
        )
        for face in item["layers"]:
            for k, part in enumerate(getattr(remaining, "geoms", [remaining])):
                name = (idx, face, k)
                materials[name] = part
        if set(item["layers"]) == {1, 2}:
            h = holes.get(idx + ":drill")
            if h and h["net"] == item["net"] and h["plated"] is True and material.covers(shape(h)):
                ring = shape(h).boundary
                adjacent = [
                    n for n in materials if n[0] == idx and materials[n].intersection(ring).length > 1e-7
                ]
                for a in adjacent:
                    for b in adjacent:
                        if a[1] != b[1]:
                            links[a].add(b)
    names = list(materials)
    lookup = {p["id"]: p for p in board["copper"]}
    index = STRtree(list(materials.values()))
    for i, key in enumerate(names):
        g = materials[key]
        for j in index.query(g):
            if j <= i:
                continue
            other = names[j]
            if key[1] != other[1] or lookup[key[0]]["net"] != lookup[other[0]]["net"]:
                continue
            if g.intersection(materials[other]).area > 1e-10:
                links[key].add(other)
                links[other].add(key)
    return materials, links


def find_path(graph, start, end, objects, width):
    material, adj = graph
    queue = [(0, 0, (k,)) for k in material if k[0] == start]
    heapq.heapify(queue)
    seen = set()
    while queue:
        changes, hops, path = heapq.heappop(queue)
        here = path[-1]
        if here in seen:
            continue
        seen.add(here)
        if here[0] == end:
            tracks = {n[0]: objects[n[0]]["width"] for n in path if objects[n[0]]["kind"] == "track"}
            return dict(
                layerChanges=changes,
                objects=[[k, f] for k, f, i in path],
                minExplicitTrackMm=min(tracks.values(), default=None),
                narrowestTrackIds=sorted(k for k, w in tracks.items() if w == min(tracks.values())),
            )
        for k in sorted(adj[here] - seen):
            o = objects[k[0]]
            if width is not None and o["kind"] == "track" and o["width"] < width:
                continue
            heapq.heappush(queue, (changes + int(here[1] != k[1]), hops + 1, path + (k,)))
    return None


def corridor(material, objects, a, b, width, cache):
    """Rolling disk on one face of the drilled copper union, no barrel shortcut."""
    from shapely.ops import unary_union

    faces = []
    net = objects[a]["net"]
    for layer in sorted(set(objects[a]["layers"]) & set(objects[b]["layers"])):
        key = (net, layer, width)
        if key not in cache:
            copper = unary_union(
                [g for (k, f, _), g in material.items() if f == layer and objects[k]["net"] == net]
            )
            inner = copper.buffer(-width / 2 / math.cos(math.pi / 256) - 1e-7, quad_segs=64)
            cache[key] = [p for p in getattr(inner, "geoms", [inner]) if p.area > 1e-9]
        terminals = [
            [g for (k, f, _), g in material.items() if k == idx and f == layer] for idx in (a, b)
        ]
        if any(
            all(any(p.intersection(t).area > 1e-9 for t in group) for group in terminals)
            for p in cache[key]
        ):
            faces.append(layer)
    return faces


def audit(board, req):
    geometry_dependency()
    from shapely.geometry import MultiPoint

    require(
        board["schema"] == GEOMETRY and board["copperLayers"] == [1, 2] and board["unit"] == "mm",
        "Expected two-layer geometry",
    )
    require(
        req["schema"] == INPUT
        and set(req) == {"schema", "pcbUuid", "sourceRevision", "loops", "separations"}
        and req["loops"],
        "Explicit power review required",
    )
    for key in ("sourceRevision", "pcbUuid"):
        require(board[key] and board[key] == req[key], "Stale identity")
    objects = {p["id"]: p for p in board["copper"]}
    require(len(objects) == len(board["copper"]), "Nonunique copper")
    for item in objects.values():
        require(
            item["layers"] and all(type(n) is int and n in (1, 2) for n in item["layers"]),
            "Invalid layer",
        )
    graph = copper_graph(board)
    cache = {}
    loops = []
    checks = []
    concerns = []
    keys = set()
    for q in req["loops"]:
        require(
            set(q) - {"minCorridorMm"}
            == {"id", "supply", "return", "maxSpanMm", "maxHullMm2", "maxLayerChanges", "minTrackMm"}
            and q["id"]
            and q["id"] not in keys,
            "Invalid loop fields",
        )
        keys.add(q["id"])
        minimum = q.get("minCorridorMm")
        if minimum is not None:
            number(minimum, True)
        elif "minCorridorMm" in q:
            concerns.append([q["id"], "unspecified", "minCorridorMm"])
        pins = []
        row = dict(id=q["id"])
        nets = []
        for key in ("maxSpanMm", "maxHullMm2", "minTrackMm"):
            if q[key] is not None:
                number(q[key], True)
            else:
                concerns.append([q["id"], "unspecified", key])
        cap = q["maxLayerChanges"]
        if cap is None:
            concerns.append([q["id"], "unspecified", "maxLayerChanges"])
        else:
            require(type(cap) is int and cap >= 0, "Invalid layer-change limit")
        for leg in ("supply", "return"):
            a, b = q[leg]
            u, v = objects[a], objects[b]
            require(
                a != b and u["kind"] == v["kind"] == "pad" and u["net"] and u["net"] == v["net"],
                "Each leg needs two physical pads of the same named net",
            )
            nets.append(u["net"])
            xy = [(p["x"], p["y"]) for p in (u, v)]
            pins.extend(xy)
            span = math.dist(*xy)
            route = find_path(graph, a, b, objects, q["minTrackMm"])
            if route is None:
                route = find_path(graph, a, b, objects, None)
                concerns.append(
                    [
                        q["id"],
                        leg,
                        "explicit_track_too_narrow" if route else "no_continuous_copper_witness",
                    ]
                )
            if route and cap is not None and route["layerChanges"] > cap:
                concerns.append([q["id"], leg, "layer_change_limit"])
            if q["maxSpanMm"] is not None and span > q["maxSpanMm"]:
                concerns.append([q["id"], leg, "terminal_span"])
            row[leg] = dict(pads=[a, b], net=u["net"], spanMm=span, witness=route)
            if minimum is not None:
                faces = corridor(graph[0], objects, a, b, minimum, cache)
                row[leg]["corridor"] = dict(diskDiameterMm=minimum, certifiedFaces=faces)
                if not faces:
                    concerns.append([q["id"], leg, "no_single_face_corridor_witness"])
        require(nets[0] != nets[1], "Supply and return must be distinct")
        row["terminalHullMm2"] = MultiPoint(pins).convex_hull.area
        if q["maxHullMm2"] is not None and row["terminalHullMm2"] > q["maxHullMm2"]:
            concerns.append([q["id"], "terminal_hull"])
        loops.append(row)
    for q in req["separations"]:
        require(
            set(q) == {"aggressor", "sensitive", "minMm", "includeOpposite"}
            and type(q["includeOpposite"]) is bool,
            "Explicit separation scope required",
        )
        a, b = q["aggressor"], q["sensitive"]
        require(a and b and a != b, "Different named nets required")
        if q["minMm"] is not None:
            number(q["minMm"], True)
        else:
            concerns.append([a, b, "unspecified_spacing"])
        sets = [[(o, *core(o)) for o in objects.values() if o["net"] == key] for key in (a, b)]
        require(all(sets), "Missing net to check")
        for opposite in [False, True] if q["includeOpposite"] else [False]:
            gaps = []
            for x, g, r in sets[0]:
                for y, h, s in sets[1]:
                    if bool(set(x["layers"]) & set(y["layers"])) == opposite:
                        continue
                    d = (
                        g.distance(h)
                        - r
                        - s
                        - x.get("geometryTolerance", 0)
                        - y.get("geometryTolerance", 0)
                    )
                    gaps.append((max(d, 0), x["id"], y["id"]))
            if not gaps:
                continue
            d, u, v = min(gaps)
            checks.append(dict(nets=[a, b], opposite=opposite, ids=[u, v], projectedGapMm=d))
            if q["minMm"] is not None and d < q["minMm"]:
                concerns.append([u, v, "projected_gap"])
    return dict(
        schema="easyeda-power-geometry-report/v1",
        status="REVIEW" if concerns else "WITHIN_DECLARED_LIMITS",
        sourceRevision=board["sourceRevision"],
        pcbUuid=board["pcbUuid"],
        loops=loops,
        separations=checks,
        concerns=concerns,
        scope="Terminal hull is not current-loop area. One connected witness only. Width applies to explicit tracks, not planes, pad necks or barrels. No current, EMI, thermal or hardware approval.",
    )


if __name__ == "__main__":
    sys.exit(execute(audit, __doc__))
