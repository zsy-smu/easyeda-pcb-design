"""Self-contained review view for a complete, replayed board routing proposal."""
import argparse
from collections import defaultdict
from html import escape
import math
from pathlib import Path
import sys
from string import Template

from build_ground_plane import shape
from check_layout import load_document
from plan_board_routes import replay, require
from plan_local_route import core
from plan_negotiated_routes import occupied
from plan_route_group import reserve
from recover_board_routes import variants


def points(body):
    return " ".join(f"{float(x):.6f},{float(y):.6f}" for x, y in body)


def copper(o):
    if o["kind"] in ("track", "slot"):
        width = float(o["width"] if o["kind"] == "track" else o["diameter"])
        return f'<polyline fill="none" stroke="currentColor" stroke-width="{width}" points="{points(o["points"])}"/>'
    if o["kind"] == "circle" or o.get("shape") == "circle":
        d = o["diameter"] if o["kind"] == "circle" else max(o["width"], o["height"])
        return f'<circle cx="{float(o["x"])}" cy="{float(o["y"])}" r="{float(d)/2}"/>'
    geom = shape(o)
    paths = []
    for ring in (geom.exterior, *geom.interiors):
        paths.append("M" + points(ring.coords) + "Z")
    return '<path fill-rule="evenodd" d="' + "".join(paths) + '"/>'


def box(coords, extra):
    xs, ys = zip(*coords)
    return " ".join(f"{v:.6f}" for v in (
        min(xs) - extra, -max(ys) - extra, max(xs) - min(xs) + 2 * extra,
        max(ys) - min(ys) + 2 * extra))


def verified(board, request, report):
    """Derive display metrics from geometry. Never accept the saved totals on trust."""
    require(report["status"] == "CANDIDATE" and report["planningOnly"] is True,
            "Complete offline board plan required")
    require((report["sourceRevision"], report["pcbUuid"]) ==
            (board["sourceRevision"], board["pcbUuid"]), "Source mismatch")
    if "recovery" in request:
        initial = {k: v for k, v in request.items() if k != "recovery"}
        runs = variants(board, initial, request["recovery"])
        i = report["selected"]
        require(report["schema"] == "easyeda-board-recovery-report/v1"
                and type(i) is int and 0 <= i < len(runs)
                and report["trials"][i]["options"] == runs[i], "Bad recovery winner")
        report = report["plan"]
    else:
        initial = request
    require(report["schema"] == "easyeda-board-routing-report/v1"
            and report["status"] == "CANDIDATE" and report["planningOnly"] is True
            and report["sourceRevision"] == board["sourceRevision"]
            and report["pcbUuid"] == board["pcbUuid"], "Mismatched plan")
    routes = report["connections"]
    metrics = replay(board, initial, routes[::-1])
    require(metrics == report["metrics"], "Stored metrics differ from full replay")
    return routes, metrics


def gap_target(board, routes, rules, limit):
    """Resolve the ID in the correct inventory. Never guess a duplicate drill ID."""
    kind, key = limit["kind"], limit["against"]
    if kind == "Board edge":
        return "板边", None, shape(dict(kind="polygon", points=board["board"])).boundary, 0
    if kind == "Keepout":
        obstacles = [o for i, o in enumerate(rules["keepouts"]) if o.get("id", i) == key]
    else:
        bucket = "holes" if kind in ("Hole", "Drill pair") else "copper"
        targets = list(board[bucket])
        for r in routes:
            if kind == "Drill pair":
                for i, (_, center, _, drill) in enumerate(occupied(r)):
                    if drill:
                        targets.append(dict(id=f'{r["net"]}:primitive:{i}', kind="circle",
                                            net=r["net"], x=center.x, y=center.y, diameter=2*drill))
            elif kind != "Via drill to SMD":
                targets.extend(reserve(dict(copper=[], holes=[]), r)[bucket])
        obstacles = [o for o in targets if o["id"] == key]
    if len(obstacles) != 1:
        return None
    p = obstacles[0]
    other, outer = core(p)
    if kind in ("Copper", "Via drill to SMD"):
        outer += p.get("geometryTolerance", 0)
    net = p.get("net")
    if p.get("ref") and "pin" in p:
        name = f'{p["ref"]}.{p["pin"]} ({net or "NC"})'
    elif kind == "Keepout":
        name = f"禁布区 {key}"
    else:
        name = f"{net} ({key})" if net else str(key)
    return name, net, other, outer


def closest_edges(board, routes, rules, limit):
    """Reconstruct the effective edges using the same copper or drill radii as replay."""
    from shapely.ops import nearest_points

    target = gap_target(board, routes, rules, limit)
    if not target:
        return None
    name, peer, other, outer = target
    for row in routes:
        if row["net"] != limit["net"]:
            continue
        for i, (layers, line, radius, drill) in enumerate(occupied(row)):
            if i != limit["primitive"] or list(layers) != limit["layers"]:
                continue
            if limit["kind"] in ("Via drill to SMD", "Drill pair"):
                if not drill:
                    continue
                radius = drill
            a, b = nearest_points(line, other)
            d = a.distance(b)
            if d <= 0 or abs(d - radius - outer - limit["gapMm"]) > 1e-8:
                continue
            ux, uy = (b.x - a.x) / d, (b.y - a.y) / d
            segment = [(a.x + ux * radius, a.y + uy * radius),
                       (b.x - ux * outer, b.y - uy * outer)]
            return name, peer, segment
    return None


def render(board, request, report, title=None):
    routes, metrics = verified(board, request, report)
    nets = sorted(metrics["physicallyLinkedPads"])
    keys = {n: f"n{i}" for i, n in enumerate(nets)}
    layers = defaultdict(list)
    endpoints = defaultdict(list)
    totals = {n: [0.0, 0, 0] for n in nets}

    def add(group, content, label="", net=None):
        attr = f' data-route="{keys[net]}"' if net in keys else ""
        layers[group].append(f'<g{attr}><title>{escape(str(label))}</title>{content}</g>')

    for plane in board.get("innerPlanes", []):
        for region in plane["polygons"]:
            add("plane" + str(plane["layer"]), copper(region), plane["net"])
    for o in board["copper"]:
        net = o["net"]
        target = net in keys and o["kind"] == "pad"
        if target:
            endpoints[net].append((o["x"], o["y"]))
        label = f'{o["id"]} · {net or "NC"}'
        if o["kind"] == "pad":
            label = f'{o.get("ref", "")}.{o.get("pin", "")} · {label}'
        for side in o["layers"]:
            group = ("terminal" if target else "fixed") + str(side)
            add(group, copper(o), label, net if target else None)
    for h in board["holes"]:
        add("holes", copper(h), h["id"])
    for i, zone in enumerate(request["rules"]["keepouts"]):
        add("keepouts", copper(zone), f'禁布区 {zone.get("id", i)}')
    for r in routes:
        n = r["net"]
        for t in r["tracks"]:
            pts = t["points"]
            endpoints[n].extend(pts)
            totals[n][0] += sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))
            totals[n][1] += len(pts) - 2
            add("track" + str(t["layer"]), copper(dict(t, kind="track")),
                f'{n} · {t["width"]} mm', n)
        for v in r["vias"]:
            totals[n][2] += 1
            outer = copper(dict(v, kind="circle"))
            hole = copper(dict(v, kind="circle", diameter=v["hole"]))
            add("vias", outer + '<g class="drill">' + hole + "</g>", n, n)
    review = metrics.get("planeReview", {})
    for cut in review.get("proposedAntipads", []):
        x, y = cut["xyMm"]
        add("cuts", copper(dict(x=x, y=y, diameter=2*cut["cutRadiusMm"], kind="circle")),
            cut["net"], cut["net"])

    def group(name):
        return f'<g id="{name}">' + "".join(layers[name]) + "</g>"

    order = ["plane15", "plane16", "fixed2", "fixed1", "terminal2", "terminal1",
             "holes", "keepouts", "track2", "track1", "vias", "cuts"]
    rows = ""
    for n in nets:
        length, bends, vias = totals[n]
        rows += (f'<button data-key="{keys[n]}" data-box="{box(endpoints[n], 2.5)}">'
                 f'<b>{escape(n)}</b><span>{length:.2f}</span><span>{bends}</span><span>{vias}</span></button>')
    limit = metrics["tightest"]
    witness = closest_edges(board, routes, request["rules"], limit)
    target = witness[0] if witness else limit["against"]
    kind = {"Copper": "铜间距", "Hole": "孔边间距", "Board edge": "板边间距",
            "Keepout": "禁布区间距", "Via drill to SMD": "过孔钻孔至贴片焊盘",
            "Drill pair": "钻孔间距"}.get(limit["kind"], limit["kind"])
    gap = f'{limit["net"]} → {target} · {kind} {limit["gapMm"]:.5f} mm'
    margin = metrics["reserveMarginMm"]
    required = limit["requiredMm"] - margin
    details = f'原要求 {required:.5f} mm，原规则余量 {limit["gapMm"] - required:.5f} mm'
    if margin:
        details += f'。额外预留 {margin:.5f} mm 后，剩余 {limit["extraMm"]:.5f} mm'
    selectors = ""
    for plane in board.get("innerPlanes", []):
        layer_name = "L2" if plane["layer"] == 15 else "L3"
        selectors += (f'<label><input type="checkbox" data-toggle="plane{plane["layer"]}">'
                      f'{layer_name} {escape(plane["net"])}</label>')
    if layers["cuts"]:
        selectors += '<label><input type="checkbox" checked data-toggle="cuts">拟开窗</label>'
    if layers["keepouts"]:
        selectors += '<label><input type="checkbox" checked data-toggle="keepouts">禁布区</label>'
    focus = marker = ""
    if witness:
        _, peer, segment = witness
        focus = (f'<button id="focusGap" data-key="{keys[limit["net"]]}" '
                 f'data-peer="{keys.get(peer, "")}" data-box="{box(segment, 1.52)}">定位最窄处</button>')
        marker = (f'<g id="witness" style="display:none"><polyline stroke="#ff497b" '
                  f'stroke-width=".036" points="{points(segment)}"/>'
                  + "".join(f'<circle fill="#ff497b" stroke="white" stroke-width=".009" '
                            f'cx="{x}" cy="{y}" r=".025"/>' for x, y in segment) + "</g>")
    template = Path(__file__).resolve().parents[1] / "assets/templates/route-view.html"
    return Template(template.read_text("utf8")).substitute(
        board=escape(title or board["pcbUuid"]), revision=escape(board["sourceRevision"]),
        focus=focus, marker=marker, details=escape(details), uuid=escape(board["pcbUuid"]),
        count=len(nets), length=f'{metrics["lengthMm"]:.2f}', bends=metrics["bends"],
        vias=metrics["vias"], rows=rows, layers="".join(map(group, order)), planes=selectors,
        outline=points(board["board"]), extents=box(board["board"], 2), gap=escape(gap),
        bottom="L4" if board.get("innerPlanes") else "L2",
        caution=("内层显示输入时的参考铜面。虚线圆为拟开窗，须重铺并复核回流与换层。"
                 if layers["cuts"] else "显示输入几何与候选布线，仍需复核参考面与回流。"))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for field in ("geometry", "request", "report"):
        ap.add_argument(field, type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--title", help="Display name. The input PCB identifier remains in the footer.")
    args = ap.parse_args()
    paths = [args.geometry, args.request, args.report]
    try:
        require(args.out.suffix.lower() == ".html" and not args.out.is_symlink(), "Choose a new HTML file")
        documents, proofs = zip(*(load_document(p) for p in paths))
        if "inputHashes" in documents[2]:
            require(documents[2]["inputHashes"] == [p["sha256"] for p in proofs[:2]], "Input hashes differ")
        page = render(*documents, title=args.title)
        require(tuple(load_document(p)[1] for p in paths) == proofs, "Inputs changed during render")
        with args.out.open("x", encoding="utf8") as fp:
            fp.write(page)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, IndexError, OverflowError) as exc:
        print("ERROR", exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
