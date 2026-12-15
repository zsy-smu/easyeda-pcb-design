"""Decode legacy EasyEDA Pro solid-pour faces and thermal spokes in millimeters."""
import math

from build_ground_plane import polygon
from check_copper_connectivity import number, pieces
from check_project_handoff import InputError

POURED_SCALE = 0.254
ARC_ERROR = 0.00025
MARGIN = 0.001


def path_points(path, scale=POURED_SCALE):
    if not isinstance(path, list) or len(path) < 5:
        raise InputError("Missing POURED path")
    points = [tuple(number(v) * scale for v in path[:2])]
    i, command = 2, None
    while i < len(path):
        if isinstance(path[i], str):
            command = path[i]
            i += 1
        size = {"L": 2, "ARC": 3}.get(command, 0)
        if not size or i + size > len(path):
            raise InputError("Unsupported or truncated POURED path")
        values = [number(v) for v in path[i:i + size]]
        end = tuple(v * scale for v in values[-2:])
        if command == "ARC":
            start = points[-1]
            theta = math.radians(values[0])
            chord = math.dist(start, end)
            if not (0 < abs(theta) < math.tau and chord > 0):
                raise InputError("Degenerate POURED arc")
            if chord / 2 * math.tan(abs(theta) / 4) > ARC_ERROR:
                dx, dy = end[0] - start[0], end[1] - start[1]
                offset = 1 / (2 * math.tan(theta / 2))
                cx = (start[0] + end[0]) / 2 - dy * offset
                cy = (start[1] + end[1]) / 2 + dx * offset
                radius = math.hypot(start[0] - cx, start[1] - cy)
                step = 2 * math.acos(max(-1, 1 - ARC_ERROR / radius))
                count = math.ceil(abs(theta) / step) if step else 10001
                if count > 10000:
                    raise InputError("POURED arc sampling budget exceeded")
                angle = math.atan2(start[1] - cy, start[0] - cx)
                for j in range(1, count):
                    t = angle + theta * j / count
                    points.append((cx + radius * math.cos(t), cy + radius * math.sin(t)))
        points.append(end)
        i += size
    return points


def parse_pours(rows, copper_layers):
    from shapely.geometry import Polygon

    owners = {}
    for r in (r for r in rows if r[0] == "POUR"):
        if (len(r) != 12 or r[1] in owners or not isinstance(r[3], str) or not r[3]
                or r[4] not in copper_layers or len(r[9]) != 2 or r[9][0] != "SOLID"):
            raise InputError("Unsupported POURED owner, layer or fill style")
        edge_width = number(r[9][1]) * 0.0254
        if edge_width < 0:
            raise InputError("Negative solid pour optimization width")
        owners[r[1]] = (r[3], r[4], edge_width)
    seen = set()
    objects = []
    for row in (r for r in rows if r[0] == "POURED"):
        if len(row) != 6 or row[2] not in owners or type(row[4]) is not bool or not row[5]:
            raise InputError("Unsupported POURED entry or missing owner")
        _, ident, owner, width, filled, contours = row
        name, layer, edge_width = owners[owner]
        common = dict(net=name, layers=[layer], pourOwner=owner, geometryTolerance=MARGIN)
        paths = [path_points(c) for c in contours]
        if filled:
            if width != 0 or any(math.dist(p[0], p[-1]) > 1e-7 for p in paths):
                raise InputError(f"{ident}: unclosed or stroked POURED face")
            g = Polygon()
            rings = []
            for p in paths:
                ring = polygon(p)
                if any(ring.crosses(other.boundary) and not ring.covers(other) for other in rings):
                    raise InputError(f"{ident}: crossing POURED contours")
                rings.append(ring)
                g = g.symmetric_difference(ring)
            if g.is_empty or not g.is_valid:
                raise InputError(f"{ident}: invalid or empty POURED face")
            # Legacy Gerber paints an optimization-width stroke around the
            # realized face boundaries, including the inside of clearance voids.
            if edge_width:
                g = g.buffer(edge_width / 2, quad_segs=64)
            for j, part in enumerate(pieces(g)):
                objects.append(dict(common, id=f"{ident}:{j}", kind="polygon",
                                    points=list(part.exterior.coords),
                                    voids=[list(h.coords) for h in part.interiors]))
        else:
            for j, path in enumerate(paths):
                objects.append(dict(common, id=f"{ident}:{j}", kind="track", points=path,
                                    width=number(width, True) * POURED_SCALE))
        seen.add(owner)
    if seen != set(owners):
        raise InputError("POUR outline is missing its realized POURED copper")
    return objects
