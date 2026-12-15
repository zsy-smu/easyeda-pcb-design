"""Soft history costs and explicit junctions for offline candidate trees."""

import math
from collections import defaultdict
from plan_negotiated_routes import require


def xy(p):
    return p["x"], p["y"]


class History:
    def __init__(self, pads, grid):
        self.pads = pads
        self.step = grid * 4
        self.hits = defaultdict(set)

    def cell(self, p):
        return tuple(round(v / self.step) for v in p)

    def miss(self, j):
        a, b = (xy(self.pads[j[k]]) for k in ("fromPadId", "toPadId"))
        n = min(1024, max(1, math.ceil(math.dist(a, b) * 2 / self.step)))
        for i in range(n + 1):
            cell = self.cell((a[0] + i / n * (b[0] - a[0]), a[1] + i / n * (b[1] - a[1])))
            self.hits[cell].add(j["net"])

    def guide(self, net, turn):
        return Guidance(self, net, turn)


class Guidance:
    weight = 1.12

    def __init__(self, history, net, turn):
        self.history = history
        self.net = net
        self.rate = min(0.8, 0.22 * turn)

    def penalty(self, pt, layer, prev, node, q, grid):
        bends = (
            prev
            and prev[2] == layer == node[2]
            and (node[0] - prev[0], node[1] - prev[1]) != (q[0] - node[0], q[1] - node[1])
        )
        extra = 0.18 if bends else 0
        if self.rate:
            owners = self.history.hits.get(self.history.cell(pt))
            if owners:
                extra += self.rate * min(2, len(owners) - (self.net in owners))
        return extra * grid


def junctions(j, rows, pads):
    """Project a new leaf onto straight sections of an already connected parent edge."""
    from shapely.geometry import Point, LineString

    a, b = j["fromPadId"], j["toPadId"]
    ranked = []
    for r in rows:
        if "junction" in r:
            continue
        for start, end in ((a, b), (b, a)):
            if start not in (r["fromPadId"], r["toPadId"]):
                continue
            for line in r["tracks"]:
                if line["layer"] not in pads[end]["layers"]:
                    continue
                for u, v in zip(line["points"], line["points"][1:]):
                    seg = LineString([u, v])
                    p = Point(xy(pads[end]))
                    t = seg.project(p)
                    if min(t, seg.length - t) < j["width"]:
                        continue
                    pt = list(seg.interpolate(t).coords[0])
                    cost = math.dist(pt, xy(pads[end]))
                    if j["width"] < cost < math.dist(xy(pads[a]), xy(pads[b])) - 0.1:
                        ranked.append(
                            (
                                cost,
                                dict(j, fromPadId=start, toPadId=end),
                                dict(parent=r["id"], point=pt, layer=line["layer"]),
                            )
                        )
    return sorted(ranked, key=lambda v: v[0])[:1]


def physical_starts(index, enabled):
    from shapely.geometry import Point, LineString

    starts = {}
    for key, row in index.items():
        if "junction" not in row:
            continue
        t = row["junction"]
        require(
            enabled and isinstance(t, dict) and set(t) == {"parent", "layer", "point"},
            "Unexpected junction",
        )
        parent = index.get(t["parent"])
        require(
            parent
            and "junction" not in parent
            and parent["net"] == row["net"]
            and row["fromPadId"] in (parent["fromPadId"], parent["toPadId"]),
            "Invalid parent",
        )
        pt = t["point"]
        require(
            type(t["layer"]) is int
            and isinstance(pt, list)
            and len(pt) == 2
            and all(type(c) in (float, int) and math.isfinite(c) for c in pt),
            "Invalid junction coordinates",
        )
        require(
            any(
                tr["layer"] == t["layer"] and LineString(tr["points"]).distance(Point(pt)) < 1e-8
                for tr in parent["tracks"]
            ),
            "Junction off parent",
        )
        starts[key] = dict(x=pt[0], y=pt[1], layers=[t["layer"]])
    return starts


def bonded_pads(board, req, pads):
    """Contract only explicit, coaxially drilled, physically overlapping annuli."""
    from build_ground_plane import shape, polygon
    from shapely.geometry import Point
    from shapely.ops import unary_union

    pairs = req.get("fixedPadContacts", [])
    require(isinstance(pairs, list) and len(pairs) <= 64, "Invalid fixed-pad contacts")
    if not pairs:
        return set()
    require(
        req.get("adaptive") and board["copperLayers"] == [1, 2],
        "Fixed contacts require a two-layer adaptive request",
    )
    drills = {o["id"]: o for o in board["holes"]}
    voids = unary_union([shape(o).buffer(0.005) for o in drills.values()])
    area = polygon(board["board"]).difference(voids)
    for o in req["rules"]["keepouts"]:
        area = area.difference(shape(o))
    merged = set()
    for entry in pairs:
        require(
            set(entry) == {"anchor", "member", "innerDiscMm"}, "Explicit inscribed pad diameter required"
        )
        a, b = (pads[entry[k]] for k in ("anchor", "member"))
        diameter = entry["innerDiscMm"]
        require(
            type(diameter) in (int, float) and math.isfinite(diameter) and diameter > 0,
            "Bad inscribed diameter",
        )
        require(
            a["net"] in req["widths"]
            and a["net"] == b["net"]
            and a.get("componentId")
            and a["componentId"] == b["componentId"]
            and a["id"] != b["id"]
            and b["id"] not in merged,
            "Same footprint and target net required",
        )
        shared = area
        for p in (a, b):
            drill = drills.get(p["id"] + ":drill")
            require(
                set(p["layers"]) == {1, 2}
                and drill
                and drill["kind"] == "circle"
                and xy(p) == xy(drill)
                and drill["diameter"] < diameter <= min(p["width"], p["height"])
                and not p.get("geometryTolerance"),
                "Unsupported contact pad geometry",
            )
            shared = shared.intersection(Point(xy(p)).buffer(diameter / 2)).intersection(shape(p))
        require(not shared.buffer(-0.025).is_empty, "No robust common annular copper on the board")
        merged.add(b["id"])
    require(merged.isdisjoint(e["anchor"] for e in pairs), "Chained or cyclic fixed contacts")
    return merged


def shoves(old, grid, separation):
    """Translate the center of an orthogonal straight run, keep two endpoints pinned."""
    if old["vias"] or len(old["tracks"]) != 1 or "junction" in old:
        return
    tr = old["tracks"][0]
    if len(tr["points"]) != 2:
        return
    a, b = tr["points"]
    dx, dy = b[0] - a[0], b[1] - a[1]
    if dx and dy:
        return
    length = abs(dx) + abs(dy)
    shift = grid * math.ceil((separation + 1e-6) / grid)
    if length <= 2 * shift + grid:
        return
    x, y = dx / length * shift, dy / length * shift
    for side in (-1, 1):
        points = [
            a,
            [a[0] + x - side * y, a[1] + y + side * x],
            [b[0] - x - side * y, b[1] - y + side * x],
            b,
        ]
        metrics = dict(
            lengthMm=length + (2 * math.sqrt(2) - 2) * shift,
            segments=3,
            bends=2,
            vias=0,
            non45Segments=0,
        )
        yield dict(
            old, tracks=[dict(tr, points=points)], metrics=metrics, method="local-45-shove", expanded=0
        )
