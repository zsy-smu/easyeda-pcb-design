#!/usr/bin/env python3
"""Check project-specific pin and critical trace rules on a native PCB source receipt."""
import argparse
from collections import defaultdict
import hashlib
import heapq
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import inspect_pcb_snapshot as snapshot

SCHEMA = "easyeda-critical-routes/v1"
SCOPE = ("PAD_NET assignment and explicit copper LINE centrelines with NORMAL vias only. "
         "Top-side local pad offsets are supplied by the caller. No pad area, fills, "
         "barrel length, impedance, return path, electrical rating or DRC verdict.")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def fields(obj, *keys):
    require(isinstance(obj, dict) and set(obj) == set(keys), f"Expected fields {keys}")


def name(value):
    require(isinstance(value, str) and value.strip() == value and value, "Expected nonempty name")
    return value


def xy(x, y):
    # Work on a 10 nm grid to absorb 0.0001 mil serialization roundoff.
    return round(snapshot.numeric(x), 5), round(snapshot.numeric(y), 5)


def path_length(lines, vias, start, end):
    """Node each layer separately. Cross layers only at an explicit same-net via."""
    from shapely.geometry import LineString, Point
    from shapely.ops import unary_union

    graph = defaultdict(dict)
    special = set(vias) | {start, end}

    def link(a, b, length):
        graph[a][b] = graph[b][a] = length

    by_layer = defaultdict(list)
    for _, layer, line, _ in lines:
        by_layer[layer].append(line)
    for layer, group in by_layer.items():
        joined = unary_union(group)
        for part in getattr(joined, "geoms", [joined]):
            coords = list(part.coords)
            for a, b in zip(coords, coords[1:]):
                # Include pad/via centres in segment interiors as well as T junctions.
                segment = LineString([a, b])
                cuts = [a, b]
                for p in special:
                    if p != a and p != b and segment.distance(Point(p)) < 1e-9:
                        cuts.append(p)
                cuts.sort(key=lambda p: math.dist(a, p))
                for u, v in zip(cuts, cuts[1:]):
                    link((layer, u), (layer, v), math.dist(u, v))
    for p in vias:
        hits = [(layer, p) for layer in by_layer if (layer, p) in graph]
        for hit in hits[1:]:
            link(hits[0], hit, 0.0)
    queue = [(0.0, 0, (1, start))]
    seen = set()
    while queue:
        length, changes, node = heapq.heappop(queue)
        if node in seen:
            continue
        seen.add(node)
        if node == (1, end):
            return length, changes
        for nxt, step in graph[node].items():
            if nxt not in seen:
                heapq.heappush(queue, (length + step, changes + int(node[0] != nxt[0]), nxt))
    return None, None


class Board:
    def __init__(self, rows, unit):
        from shapely.geometry import LineString

        self.factor = {"mm": 1.0, "mil": .0254}[unit]
        info = snapshot.measure(rows, self.factor, None, None, 0)
        self.layers = info["activeCopperLayerIds"]
        self.vias = defaultdict(list)
        for via in info["vias"]:
            self.vias[via["net"]].append(xy(*via["centerMm"]))
        self.lines = defaultdict(list)
        self.fills = defaultdict(int)
        self.components, self.footprints, self.pins = {}, {}, {}
        refs = {}
        for (kind, ident), (_, obj) in rows.items():
            if kind == "ATTR" and obj["key"] in ("Designator", "Footprint"):
                owner = obj["parentId"]
                if ("COMPONENT", owner) not in rows:
                    continue
                dest = refs if obj["key"] == "Designator" else self.footprints
                require(owner not in dest, "Repeated component attribute")
                dest[owner] = name(obj["value"])
            elif kind == "LINE" and obj["layerId"] in self.layers:
                line = LineString([xy(*(obj[p + k] * self.factor for k in "XY"))
                                   for p in ("start", "end")])
                require(line.length > 0, "Sub-grid LINE")
                self.lines[obj["netName"]].append(
                    (ident, obj["layerId"], line, obj["width"] * self.factor))
            elif kind == "FILL" and obj["layerId"] in self.layers:
                self.fills[str(obj["layerId"])] += 1
            elif kind in ("ARC", "POLY", "TRACK", "BEZIER") and obj.get("layerId") in self.layers:
                raise ValueError(f"Unsupported copper trace type {kind}")
        for owner, ref in refs.items():
            require(ref not in self.components, f"Ambiguous designator {ref}")
            self.components[ref] = (rows["COMPONENT", owner][1], self.footprints.get(owner))
        for (kind, ident), (_, obj) in rows.items():
            if kind != "PAD_NET":
                continue
            tag, owner, pin, pad = json.loads(ident)
            require(tag == kind and owner in refs and name(pad), "Bad pad identity")
            if pin == "" and obj["padNet"] == "":
                continue
            label = refs[owner] + "." + name(pin)
            require(label not in self.pins, f"Multiple physical pads for {label} unsupported")
            self.pins[label] = snapshot.net_name(obj)

    def anchor(self, spec):
        fields(spec, "pin", "footprint", "offsetMm")
        ref, _ = name(spec["pin"]).rsplit(".", 1)
        c, footprint = self.components[ref]
        require(footprint == name(spec["footprint"]), f"Footprint changed for {ref}")
        angle = snapshot.numeric(c["angle"]) % 360
        require(c["layerId"] == 1 and angle % 90 == 0, "Need orthogonal top-side anchor")
        offset = spec["offsetMm"]
        require(isinstance(offset, list) and len(offset) == 2, "Expected [dx,dy] in mm")
        dx, dy = map(snapshot.numeric, offset)
        for _ in range(int(angle // 90)):
            dx, dy = -dy, dx
        return xy(snapshot.numeric(c["x"]) * self.factor + dx,
                  snapshot.numeric(c["y"]) * self.factor + dy)

    def check(self, rule):
        common = ("kind", "id", "basis", "net")
        kind, net = rule["kind"], name(rule["net"])
        if kind == "pins":
            fields(rule, *common, "pins", "exclusive")
            pins = rule["pins"]
            require(isinstance(pins, list) and pins and all(name(p) for p in pins)
                    and len(set(pins)) == len(pins) and type(rule["exclusive"]) is bool,
                    "Expected unique pins and an explicit exclusive flag")
            actual = {p for p, n in self.pins.items() if n == net}
            missing = sorted(set(pins) - actual)
            extra = sorted(actual - set(pins)) if rule["exclusive"] else []
            return dict(ok=not missing and not extra, missingOrWrong=missing, extra=extra,
                        observed={p: self.pins.get(p) for p in missing})
        lines = self.lines[net]
        if kind == "path":
            fields(rule, *common, "start", "end", "maxMm", "maxChanges")
            maximum = snapshot.numeric(rule["maxMm"], True)
            limit = rule["maxChanges"]
            require(type(limit) is int and limit >= 0, "Invalid maxChanges")
            a, b = rule["start"], rule["end"]
            start, end = self.anchor(a), self.anchor(b)
            require(start != end and a["pin"] != b["pin"], "Need distinct path endpoints")
            wrong = [s["pin"] for s in (a, b) if self.pins.get(s["pin"]) != net]
            length, changes = (None, None) if wrong else path_length(lines, self.vias[net], start, end)
            return dict(ok=length is not None and length <= maximum + 1e-9 and changes <= limit,
                        lengthMm=length, layerChanges=changes, wrongPins=wrong,
                        startMm=start, endMm=end,
                        reason="pin mismatch" if wrong else "no explicit path" if length is None else None)
        if kind == "spacing":
            fields(rule, *common, "otherNet", "minMm")
            other = name(rule["otherNet"])
            require(other != net, "Spacing needs distinct nets")
            minimum = snapshot.numeric(rule["minMm"], True)
            closest = min(((a.distance(b) - (wa + wb) / 2, layer, i, j)
                           for i, layer, a, wa in lines
                           for j, plane, b, wb in self.lines[other] if layer == plane), default=None)
            if closest is None:
                return dict(ok=False, reason="no comparable same-layer LINE pair")
            gap, layer, i, j = closest
            return dict(ok=gap + 1e-9 >= minimum, gapMm=gap, layerId=layer, lineIds=[i, j])
        if kind == "layers":
            fields(rule, *common, "allowed", "maxVias")
            layers, maximum = rule["allowed"], rule["maxVias"]
            require(isinstance(layers, list) and layers and all(type(k) is int and k in self.layers for k in layers)
                    and type(maximum) is int and maximum >= 0, "Invalid layer or via constraint")
            lengths = defaultdict(float)
            for _, layer, line, _ in lines:
                lengths[layer] += line.length
            count = len(self.vias[net])
            return dict(ok=bool(lines) and set(lengths) <= set(layers) and count <= maximum,
                        lineLengthMm=dict(lengths), viaCount=count)
        raise ValueError(f"Unknown rule kind {kind}")


def audit(raw, spec):
    fields(spec, "schema", "project", "pcb", "sourceUnit", "rules")
    require(spec["schema"] == SCHEMA and spec["sourceUnit"] in ("mil", "mm"), "Bad schema or unit")
    meta, rows = snapshot.parse(raw)
    require(meta["origin"] == "cli" and meta["suppliedBodyHash"] and
            (meta["project"], meta["pcb"]) == (name(spec["project"]), name(spec["pcb"])),
            "Need matching CLI PCB receipt with recordsSha256")
    board = Board(rows, spec["sourceUnit"])
    require(isinstance(spec["rules"], list) and spec["rules"], "Expected nonempty rules")
    results = {}
    for rule in spec["rules"]:
        key = name(rule["id"])
        require(key not in results and name(rule["basis"]), "Repeated id or no basis")
        results[key] = dict(rule=rule, **board.check(rule))
    failed = [k for k, v in results.items() if not v["ok"]]
    return dict(schema="easyeda-critical-routes-report/v1", source=meta, sourceUnit=spec["sourceUnit"],
                status="FAIL" if failed else "PASS", failed=failed, checks=results,
                fixedFillCounts=dict(board.fills), scope=SCOPE)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", type=Path)
    ap.add_argument("settings", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    try:
        from shapely.errors import ShapelyError
    except ImportError:
        print("ERROR: Shapely 2.x required", file=sys.stderr)
        return 2
    try:
        raw, settings = args.source.read_bytes(), args.settings.read_bytes()
        spec = json.loads(settings.decode("utf-8-sig"), object_pairs_hook=snapshot.unique_object)
        report = audit(raw, spec)
        report["settingsSha256"] = hashlib.sha256(settings).hexdigest()
        encoded = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False)
        require(args.source.read_bytes() == raw and args.settings.read_bytes() == settings,
                "Inputs changed during analysis")
        with args.out.open("x", encoding="utf-8") as f:
            f.write(encoded + "\n")
        print(json.dumps(dict(status=report["status"], failed=report["failed"],
                              count=len(report["checks"]), fixedFillCounts=report["fixedFillCounts"])))
        return int(bool(report["failed"]))
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError, OSError, ShapelyError,
            snapshot.CliError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
