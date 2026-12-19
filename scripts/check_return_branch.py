"""Test two-layer local return topology by cutting only a copy of the exported copper."""
from io import BytesIO
from zipfile import BadZipFile

from check_copper_connectivity import evaluate_copper, load_copper, number, pad_shape, pieces
from pcb_study import check, key, num, run


def intervention(probe, pads, plated, unplated):
    """Validate each virtual cut against the original drill and pad locations."""
    from shapely import Point, box

    if set(probe) == {"viaMm"}:
        x, y = map(number, probe["viaMm"])
        point = Point(x, y)
        hits = [i for i, hole in enumerate(plated) if hole.contains(point)]
        check(len(hits) == 1 and plated[hits[0]].centroid.distance(point) < 0.0001,
              "Expected exactly one plated drill centered at viaMm")
        return hits[0], None, None
    check(set(probe) == {"layer", "cutMm"} and type(probe["layer"]) is int
          and probe["layer"] in (1, 2), "Specify viaMm or a single layer and cutMm")
    layer = probe["layer"]
    x1, y1, x2, y2 = map(number, probe["cutMm"])
    check(x1 < x2 and y1 < y2, "Cut needs positive width and height")
    area = box(x1, y1, x2, y2)
    check(not any(area.intersects(h) for h in plated + unplated), "Cut intersects drill")
    check(not any(layer in p["layers"] and area.intersects(pad_shape(p)) for p in pads),
          "Cut intersects pad")
    return None, layer, area


def single_neck(copper, area):
    from shapely import LineString

    section = copper.intersection(area)
    if len(pieces(section)) != 1 or section.geom_type != "Polygon" or section.interiors:
        return False
    corners = list(area.exterior.coords)
    # Opposite edges must each intersect one unbroken interval. An oversized
    # rectangle that removes two parallel bridges cannot prove a single neck.
    contacts = []
    for a, b in zip(corners, corners[1:]):
        hit = section.intersection(LineString([a, b]))
        if not hit.is_empty and (hit.geom_type != "LineString" or hit.length <= 1e-7):
            return False
        contacts.append(not hit.is_empty)
    return contacts in ([True, False, True, False], [False, True, False, True])


def check_variant(material, args, cuts, net, tol):
    # For perturbed copper only check topology. Original coverage is enforced
    # separately at nominal, never redefine the expected pad dimensions.
    pth, npth, pads, threshold, expected, stats, counts = args

    def inspect(layers, skip=None):
        return evaluate_copper(layers, pth, npth, pads, threshold if tol == 0 else 1e-9,
                               expected, stats, counts, skip_barrel=skip)

    base = inspect(material)
    issues = []
    if not base["passed"]:
        issues.append(dict(code="invalidBaseline", shorts=base["copperShorts"], nc=base["ncContacts"],
                           missing=base["missingOrDamagedPads"],
                           disconnected=[n for n, row in base["netConnectivity"].items() if not row["connected"]],
                           islands=len(base["unassignedIslands"])))
        return issues
    all_pads = frozenset(p["id"] for p in pads if p["net"] == net)
    for name, local, (skip, layer, area) in cuts:
        changed = material.copy()
        if area is not None:
            if not single_neck(material[layer], area):
                issues.append(dict(code="notOneNeck", test=name))
                continue
            changed[layer] = material[layer].difference(area)
        after = inspect(changed, skip)
        groups = after["netConnectivity"][net]["groups"]
        other = [n for n, row in after["netConnectivity"].items() if n != net and not row["connected"]]
        if len(groups) != 2 or {frozenset(g) for g in groups} != {local, all_pads - local}:
            issues.append(dict(code="bypassOrWrongPartition", test=name, actualGroups=groups))
        if (other or after["missingOrDamagedPads"] or after["copperShorts"] or after["ncContacts"]):
            issues.append(dict(code="collateralChange", test=name, otherNets=other))
    return issues


def load_screen(export, expected, tol):
    check(tol == 0 or tol >= 0.005, "Use 0 for strict rendering or at least 0.005 mm for sensitivity")
    screen = {"arcStrokes": 0, "reentrantRings": 0} if tol else None
    try:
        raw, *args = load_copper(BytesIO(export), expected, screen=screen)
    except (BadZipFile, RuntimeError) as exc:
        raise ValueError("Cannot read manufacturing archive") from exc
    check(type(expected.get("expectedPadCount")) is int and expected["expectedPadCount"] == len(args[2]),
          "Require independent physical pad count")
    return raw, args, screen


def variants(raw, tol):
    for delta in ([0, -tol, tol] if tol else [0]):
        material = raw if not delta else {i: g.buffer(delta, quad_segs=16) for i, g in raw.items()}
        yield delta, material


def solve(export, expected, job):
    check(set(job) == {"schema", "basis", "net", "tests", "screenToleranceMm"}
          and job["schema"] == "easyeda-return-branch/v1", "Expected easyeda-return-branch/v1")
    basis, net = key(job["basis"]), key(job["net"])
    tests = job["tests"]
    check(isinstance(tests, list) and tests, "Declare at least one branch")
    tol = num(job["screenToleranceMm"])
    raw, args, screen = load_screen(export, expected, tol)
    pth, npth, pads = args[:3]
    ids = {key(p["id"]) for p in pads if p["net"] == net}
    cuts, names = [], set()
    for t in tests:
        check(set(t) == {"id", "localPads", "probe"} and key(t["id"]) not in names, "Unique test id required")
        names.add(t["id"])
        local = t["localPads"]
        check(isinstance(local, list) and local and len(set(local)) == len(local)
              and set(local) < ids, "Local pads must be a nonempty proper subset of the net")
        probe = t["probe"]
        check(isinstance(probe, dict) and all(isinstance(v, list) for k, v in probe.items() if k != "layer"),
              "Coordinates must be arrays in Gerber mm")
        cuts.append((t["id"], frozenset(local), intervention(probe, pads, pth, npth)))
    results = []
    for delta, material in variants(raw, tol):
        issues = check_variant(material, args, cuts, net, delta)
        results.append(dict(offsetMm=delta, issues=issues))
        if delta == 0 and issues:
            break
    status = "FAIL" if results[0]["issues"] else "HOLD" if any(r["issues"] for r in results) else "PASS"
    return dict(schema="easyeda-return-branch-report/v1", status=status, net=net, basis=basis,
                tests=tests, variants=results, topologyScreen=screen, physicalPTH=len(pth),
                scope="Predicted pad partitions after independent virtual interventions, two layers only. "
                      "Optional arc/ring rendering and uniform copper offsets are sensitivity screens. "
                      "No claim about current distribution, padless stubs, EMI, fab tolerance or native DRC.")


if __name__ == "__main__":
    raise SystemExit(run(__doc__, ("export", "expected", "job"), solve, binary=("export",)))
