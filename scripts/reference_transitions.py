"""Opt-in outer routing through two named planes. All cuts are proposals in mm."""
import math

from check_copper_connectivity import number
from plan_local_route import core, distance_index
from plan_negotiated_routes import require


def inset(geometry, distance):
    # Keep chord error on the conservative side around inner and outer corners.
    from shapely import prepare
    region = geometry.buffer(-outward(distance), quad_segs=32)
    prepare(region)
    return region


def outward(distance):
    return distance / math.cos(math.pi / 128) + 1e-7


class ViaWindow:
    """One attempt's exclusions and bounded diagnostics, no global counters."""

    def __init__(self, policy, additions):
        self.policy = policy
        self.cap = policy.cap
        self.pitch = policy.pitch
        self.gap = distance_index(additions)
        self.checks = {}

    def record(self, reason, pt):
        if reason not in self.checks:
            self.checks[reason] = dict(count=0, firstXYmm=[pt.x, pt.y])
        self.checks[reason]["count"] += 1
        return reason == "passed"

    def __call__(self, pt):
        p = self.policy
        if not p.centres.covers(pt):
            return self.record("planeOrWeb", pt)
        if p.fixed_gap(pt, p.radius) < 0:
            return self.record("fixedProjection", pt)
        if self.gap(pt, p.radius) < 0:
            return self.record("priorRouteOrCut", pt)
        return True


class Transitions:
    """Policy and immutable base masks. Rebuild exclusions from retained work only."""

    def __init__(self, board, request, rules, material):
        from shapely.geometry import Polygon

        ref = request["reference"]
        spec = ref["transitions"]
        require(isinstance(spec, dict)
                and set(spec) == {"nets", "bottomNet", "clearanceMm", "webMm", "basis"},
                "Specify permitted nets, bottom reference, antipad clearance, web and basis")
        self.basis = spec["basis"]
        require(isinstance(self.basis, str) and self.basis.strip(), "Missing transition basis")
        ns = spec["nets"]
        require(isinstance(ns, list) and ns and all(isinstance(n, str) for n in ns)
                and len(ns) == len(set(ns))
                and set(ns) <= request["widths"].keys(), "Invalid transition net list")
        self.allowed = frozenset(ns)
        self.refs = [ref["net"], spec["bottomNet"]]
        require([p["net"] for p in board["innerPlanes"]] == self.refs
                and all(n in request["protectedNets"] for n in self.refs),
                "Require exact protected L2 and L3 references in stack order")
        for net in ns:
            pins = [o for o in board["copper"] if o["net"] == net]
            require(len(pins) == 2 and all(o["kind"] == "pad" and len(o["layers"]) == 1
                                           for o in pins),
                    "Allow transitions on point-to-point SMD nets only")
        self.web = number(spec["webMm"], True)
        self.margin = number(ref["marginMm"])
        gap = number(spec["clearanceMm"], True)
        require(all(n in rules["clearanceByNet"] and gap >= rules["clearanceByNet"][n]
                    for n in self.allowed.union(self.refs)), "Antipad gap below copper clearance")
        self.radius = rules["viaDiameter"] / 2 + gap
        self.pitch = 2 * self.radius + self.web
        self.cap = request["maxViasPerConnection"]
        self.fixed = len(board["copper"])
        self.faces = {width: {face: inset(region, width / 2 + self.margin)
                              for face, region in material.items()}
                      for width in {request["widths"][n] for n in ns}}
        # A complete ring of original copper must remain outside each proposed cut.
        both = material[1].intersection(material[2]).intersection(Polygon(board["board"]))
        self.centres = inset(both, self.radius + self.web)
        self.fixed_gap = distance_index(list(self._obstacles(board["copper"])))

    def _obstacles(self, objects):
        for obj in objects:
            # Protect old traces and terminal copper even when the trace itself
            # would pass the ordinary outer-layer clearance test.
            if obj["kind"] in ("track", "pad", "circle") or obj.get("fixedExtensionOf"):
                geom, r = core(obj)
                tol = number(obj.get("geometryTolerance", 0))
                require(tol >= 0, "Negative geometry tolerance")
                yield geom, r + tol + self.margin

    def window(self, current, net, width, standard):
        from shapely import prepare
        from shapely.geometry import Point
        from shapely.ops import unary_union

        allowed = net in self.allowed
        regions = self.faces[width] if allowed else standard
        additions = current["copper"][self.fixed:]
        centres = [Point(p["x"], p["y"]) for p in additions if p["kind"] == "circle"]
        if centres:
            distance = outward(self.radius + self.margin + width / 2)
            holes = unary_union([p.buffer(distance, quad_segs=32) for p in centres])
            regions = {f: g.difference(holes) for f, g in regions.items()}
            for g in regions.values():
                prepare(g)
        if not allowed:
            return regions, None
        prior = list(self._obstacles(additions))
        # No overlapping antipads even for other nets with slightly different margins.
        prior.extend((p, self.pitch - self.radius) for p in centres)
        return regions, ViaWindow(self, prior)

    def clear_landings(self, row):
        """Only the two incident legs may enter a via's reference void, once each."""
        from shapely.geometry import Point, LineString
        limit = self.radius + row["requestedWidth"] / 2 + self.margin + 1e-8
        for index, via in enumerate(row["vias"]):
            pt = Point(via["x"], via["y"])
            for i, track in enumerate(row["tracks"]):
                pts = track["points"]
                if i == index:
                    pts = pts[::-1]
                inside = i in (index, index + 1)
                for a, b in zip(pts, pts[1:]):
                    if not inside and LineString([a, b]).distance(pt) <= limit:
                        return False
                    if inside and Point(b).distance(pt) > limit:
                        inside = False
        return True

    def audit(self, board, routes, standard):
        """Replay against all other trees irrespective of routing order."""
        from shapely.geometry import Point, LineString
        from plan_route_group import reserve

        edits = []
        changed = self.refs[0] != self.refs[1]
        with_vias = [r for r in routes if r["vias"]]
        copper = {r["id"]: reserve(dict(copper=[], holes=[]), r)["copper"] for r in routes}
        for row in routes:
            net = row["net"]
            require(not row["vias"] or net in self.allowed, "Unapproved reference transition")
            require(self.clear_landings(row), "Trace re-enters its own reference void")
            # Recheck late antipads against early routes, including their full width.
            compare = routes if row["vias"] else with_vias
            extra = [o for r in compare if r is not row for o in copper[r["id"]]]
            other = dict(board, copper=board["copper"] + extra)
            width = row["requestedWidth"]
            regions, legal = self.window(other, net, width, standard[width])
            for tr in row["tracks"]:
                require(regions[tr["layer"]].covers(LineString(tr["points"])),
                        "Reference void or foreign antipad on " + net)
            seen = []
            for via in row["vias"]:
                xy = [via["x"], via["y"]]
                require(legal(Point(xy)), "Antipad would cut reference copper or protected track")
                require(all(math.dist(xy, old) > self.pitch + 1e-8 for old in seen),
                        "Insufficient web between proposed antipads")
                seen.append(xy)
                edits.append(dict(net=net, connection=row["id"], xyMm=xy,
                                  cutRadiusMm=self.radius, layers=[15, 16],
                                  referenceChange=changed))
        return dict(proposedAntipads=edits, referenceNets=self.refs, webMm=self.web,
                    basis=self.basis, returnReviewRequired=bool(edits),
                    scope="Proposal only. Rebuild both planes, verify clearance, reference continuity, "
                          "return transfer, connectivity and DRC before accepting.")
