#!/usr/bin/env python3
"""Read-only PCB inventory and change index from EasyEDA document source receipts."""
import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
from types import SimpleNamespace
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lceda_cli import verify_source, CliError


def unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Repeated JSON key")
    return obj


def numeric(n, positive=False):
    if type(n) not in (int, float) or not math.isfinite(n) or (positive and n <= 0):
        raise ValueError("Invalid coordinate or dimension")
    return n


def parse(raw):
    item = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_object)
    data = item["data"]
    source = data["source"]
    if item["status"] == "COMPLETED" and item.get("action") == "source":
        doc = item["active"]
        project, uid = doc["parentProjectUuid"], doc["uuid"]
        if doc["documentType"] != 3 or not all((project, doc["tabId"], item["session"])):
            raise ValueError("Expected complete PCB session identity")
        origin = "cli"
    elif item["status"] == "RESPONSE_RECEIVED" and item.get("command") == "sys.getDocumentSource":
        if data["documentType"] != 3:
            raise ValueError("Expected archived PCB receipt")
        project, uid = None, data["documentUuid"]
        origin = "legacy-archive"
    else:
        raise ValueError("Expected a successful PCB source receipt")
    if not isinstance(uid, str) or not uid or (origin == "cli" and not isinstance(project, str)):
        raise ValueError("Missing document UUID")
    digest = verify_source(source, SimpleNamespace(type="pcb", document=uid))
    if "recordsSha256" in data and data["recordsSha256"] != digest:
        raise ValueError("Source body checksum mismatch")
    rows = {}
    decoder = json.JSONDecoder(object_pairs_hook=unique_object)
    lines = source.rstrip("\r\n").split("\n")
    for i, line in enumerate(lines):
        line = line.rstrip("\r")
        meta, offset = decoder.raw_decode(line)
        if line[offset:offset+2] != "||":
            raise ValueError(f"Bad separator at source line {i + 1}")
        obj, end = decoder.raw_decode(line, offset + 2)
        if not isinstance(obj, dict) or (line[end:] != "|" and not (end == len(line) and i == len(lines) - 1)):
            raise ValueError(f"Malformed record at source line {i + 1}")
        if i == 0:
            continue
        key = (meta["type"], meta["id"])
        if any(not isinstance(k, str) or not k for k in key) or key in rows or key[0] == "DOCHEAD":
            raise ValueError(f"Duplicate or invalid record at line {i + 1}")
        # Keep all nonvolatile metadata. A serialization ticket is not object identity.
        rows[key] = ({k: v for k, v in meta.items() if k not in ("ticket", "type", "id")}, obj)
    if not rows:
        raise ValueError("Empty source")
    return dict(origin=origin, project=project, pcb=uid, bytes=len(raw),
                receiptSha256=hashlib.sha256(raw).hexdigest(), bodySha256=digest,
                suppliedBodyHash="recordsSha256" in data), rows


def net_name(obj):
    name = obj.get("netName", obj.get("padNet"))
    if not isinstance(name, str):
        raise ValueError("Expected string netName or padNet")
    return name


def measure(rows, factor, min_hole, min_diameter, uncertainty):
    layers = {}
    totals = Counter()
    nets, vias, extra = {}, [], Counter()
    for (kind, _), (_, obj) in rows.items():
        totals[kind] += 1
        if kind == "LAYER":
            lid = obj["layerId"]
            if type(lid) != int or lid in layers or type(obj["use"]) != bool:
                raise ValueError("Missing or inconsistent layer declaration")
            layers[lid] = obj["layerType"] if obj["use"] else None
    copper = {lid for lid, typ in layers.items() if typ in ("TOP", "BOTTOM", "SIGNAL", "PLANE")}
    if layers.get(1) != "TOP" or layers.get(2) != "BOTTOM":
        raise ValueError("Unknown active outer layers")
    def record(name):
        return nets.setdefault(name, dict(lineCount=0, lineLengthMm=0, lineLayers=set(),
                                           viaCount=0, narrowestLine=None, non45LineCount=0,
                                           standalonePlatedPadCount=0, otherRecordCounts=Counter()))

    plated = []
    for (kind, ident), (_, obj) in rows.items():
        if kind not in ("LINE", "VIA"):
            if kind == "NET":
                key = json.loads(ident)
                if not isinstance(key, list) or len(key) != 2 or key[0] != "NET" or not isinstance(key[1], str):
                    raise ValueError("Unknown NET identifier layout")
                name = key[1]
            elif "netName" in obj or "padNet" in obj:
                name = net_name(obj)
            else:
                continue
            rec = record(name)
            rec["otherRecordCounts"][kind] += 1
            if kind == "PAD" and obj.get("plated") is True and obj.get("hole"):
                rec["standalonePlatedPadCount"] += 1
                plated.append(dict(id=ident, net=name, layer=obj["layerId"],
                                   centerMm=[numeric(obj[k]) * factor for k in ("centerX", "centerY")],
                                   holeSourceUnits=obj["hole"]))
            continue
        if kind == "LINE" and obj["layerId"] not in copper:
            if obj["layerId"] not in layers or obj["layerId"] == 12 or layers[obj["layerId"]] is None:
                raise ValueError(f"Unresolved LINE layer for {ident}")
            extra[obj["layerId"]] += 1
            continue
        name = net_name(obj)
        rec = record(name)
        if kind == "VIA":
            if obj["viaType"] != "NORMAL" or obj.get("ruleName") or obj.get("unusedInnerLayers"):
                raise ValueError(f"Unsupported via type, span or rule on {ident}")
            hole = numeric(obj["holeDiameter"], True) * factor
            dia = numeric(obj["viaDiameter"], True) * factor
            if hole >= dia:
                raise ValueError(f"Invalid via dimensions on {ident}")
            flags, borderline = [], []
            for key, measured, requested in (("hole", hole, min_hole), ("diameter", dia, min_diameter)):
                if requested is None:
                    continue
                if uncertainty and abs(measured - requested) <= uncertainty:
                    borderline.append(key)
                elif measured < requested:
                    flags.append(key)
            vias.append(dict(id=ident, net=name, centerMm=[numeric(obj[k]) * factor for k in ("centerX", "centerY")],
                             holeMm=hole, diameterMm=dia, below=flags, borderline=borderline))
            rec["viaCount"] += 1
        else:
            a, b = [[numeric(obj[p + k]) * factor for k in ("X", "Y")] for p in ("start", "end")]
            w = numeric(obj["width"], True) * factor
            if a == b:
                raise ValueError(f"Zero length LINE on {ident}")
            dx, dy = abs(a[0]-b[0]), abs(a[1]-b[1])
            if min(dx, dy, abs(dx-dy)) > 1e-5:
                rec["non45LineCount"] += 1
            rec["lineCount"] += 1
            rec["lineLayers"].add(obj["layerId"])
            rec["lineLengthMm"] += math.dist(a, b)
            if not rec["narrowestLine"] or w < rec["narrowestLine"]["widthMm"]:
                rec["narrowestLine"] = dict(id=ident, layer=obj["layerId"], widthMm=w, startMm=a, endMm=b)
    for n in nets.values():
        n["lineLayers"] = sorted(n["lineLayers"])
        if not n["lineCount"]:
            n["lineLengthMm"] = None
    return dict(recordCounts=dict(totals), activeCopperLayerIds=sorted(copper),
                excludedLineLayers=dict(extra), nets=nets, vias=vias, standalonePlatedPads=plated)


def changes(old, new):
    diff = []
    for k in sorted(old.keys() | new.keys()):
        prior, current = old.get(k), new.get(k)
        if prior == current:
            continue
        row = dict(kind=k[0], id=k[1], action="added" if prior is None else "removed" if current is None else "changed")
        a, b = prior[1] if prior else {}, current[1] if current else {}
        row["fields"] = sorted((a.keys() ^ b.keys()) | {f for f in a.keys() & b.keys() if a[f] != b[f]})
        if prior and current and prior[0] != current[0]:
            row["fields"].append("@metadata")
        for label, obj in (("before", a), ("after", b)):
            row[label] = {f: obj[f] for f in ("netName", "padNet", "layerId", "width", "holeDiameter",
                                               "viaDiameter", "centerX", "centerY", "x", "y", "angle") if f in obj}
        diff.append(row)
    return diff


def fixed_fill_review(old, new, delta, layers):
    """A document receipt alone cannot prove that fixed copper clears a new hole."""
    fixed = {obj.get("layerId") for rows in (old, new)
             for (kind, _), (_, obj) in rows.items() if kind == "FILL"}
    affected = sorted(fixed & layers)
    if not affected:
        return None
    triggers = []
    for row in delta:
        kind, ident = row["kind"], row["id"]
        fields = set(row["fields"])
        if kind == "ATTR":
            if not any(rows.get((kind, ident), (None, {}))[1].get("key") == "Footprint"
                       for rows in (old, new)):
                continue
        elif kind == "COMPONENT":
            if not fields.intersection({"x", "y", "layerId", "angle", "mirror", "footprintUuid"}):
                continue
        elif kind not in {"PAD", "VIA", "PAD_NET", "HOLE", "SLOT", "LAYER", "LAYER_PHYS"}:
            continue
        triggers.append([kind, ident])
    if not triggers:
        return None
    return dict(layerIds=affected, triggers=triggers,
                fillRecordsChanged=any(d["kind"] == "FILL" for d in delta),
                action="Review fixed copper, holes and antipads on all affected layers, even after refill. "
                       "Includes potential footprint holes. This is not evidence of a collision.")


def inspect(raw, unit, previous=None, min_hole=None, min_diameter=None, uncertainty=0):
    factor = {"mil": .0254, "mm": 1.0}[unit]
    if numeric(uncertainty) < 0:
        raise ValueError("Negative measurement uncertainty")
    for n in (min_hole, min_diameter):
        if n is not None:
            numeric(n, True)
    src, rows = parse(raw)
    report = dict(schema="easyeda-pcb-inventory/v1", source=src, sourceUnit=unit,
                  requestedViaMinimumMm=dict(hole=min_hole, diameter=min_diameter), uncertaintyMm=uncertainty,
                  scope="Lengths cover copper LINE only. NORMAL VIA excludes plated pads. Separate PAD count "
                        "excludes embedded footprint geometry. No connectivity, DRC, manufacturing or current verdict.",
                  **measure(rows, factor, min_hole, min_diameter, uncertainty))
    if previous is not None:
        old, old_rows = parse(previous)
        if old["pcb"] != src["pcb"] or old["project"] != src["project"] or old["origin"] != src["origin"]:
            raise ValueError("Cannot compare different PCB, project or receipt type")
        report.update(previous=old, changes=changes(old_rows, rows),
                      changeScope="Object payloads by type and ID. Raw source units. Header, order and ticket excluded.")
        layers = set(report["activeCopperLayerIds"])
        layers.update(obj["layerId"] for (kind, _), (_, obj) in old_rows.items()
                      if kind == "LAYER" and obj.get("layerType") in ("TOP", "BOTTOM", "SIGNAL", "PLANE"))
        review = fixed_fill_review(old_rows, rows, report["changes"], layers)
        if review:
            report["fixedFillReview"] = review
    return report


def brief(report, selected=(), limit=6):
    counts, nets, vias = report["recordCounts"], report["nets"], report["vias"]
    below = [v for v in vias if v["below"]]
    borderline = [v for v in vias if v["borderline"]]
    missing = set(selected) - nets.keys()
    if missing:
        raise ValueError(f"No records for requested net(s): {sorted(missing)}")
    chosen = list(dict.fromkeys(selected)) or sorted(nets, key=lambda k: (-(nets[k]["lineLengthMm"] or 0), k))
    result = dict(status="BELOW_MINIMUM" if below else "REVIEW" if borderline else "INVENTORY",
                  pcb=report["source"]["pcb"], bodySha256=report["source"]["bodySha256"],
                  projectIdentityAvailable=report["source"]["project"] is not None,
                  activeCopperLayerIds=report["activeCopperLayerIds"], componentCount=counts.get("COMPONENT", 0),
                  lineCount=sum(r["lineCount"] for r in nets.values()), viaCount=len(vias),
                  viaMinimumMm=report["requestedViaMinimumMm"], belowMinimumCount=len(below),
                  borderlineCount=len(borderline), uncertaintyMm=report["uncertaintyMm"],
                  viaExamples=(below + [v for v in borderline if not v["below"]])[:limit],
                  indexedNetCount=len(nets),
                  nets={k: nets[k] for k in chosen[:limit]}, omittedNetCount=len(nets)-min(limit,len(chosen)),
                  scope=report["scope"])
    if "changes" in report:
        delta = sorted(report["changes"], key=lambda r: r["kind"] == "POURED")
        if "fixedFillReview" in report:
            review = report["fixedFillReview"]
            result["fixedFillReview"] = dict(review, triggers=review["triggers"][:limit],
                                              triggerCount=len(review["triggers"]))
            if result["status"] == "INVENTORY":
                result["status"] = "REVIEW"
        result.update(changesByKind=dict(Counter(r["kind"] for r in delta)),
                      changeCount=len(delta), changedIdExamples=[(r["kind"], r["id"]) for r in delta[:limit]])
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--source-unit", choices=("mil", "mm"), required=True)
    parser.add_argument("--before", type=Path)
    parser.add_argument("--min-via-hole-mm", type=float)
    parser.add_argument("--min-via-diameter-mm", type=float)
    parser.add_argument("--uncertainty-mm", type=float, default=0,
                        help="Explicit measurement uncertainty. Borderline dimensions need review.")
    parser.add_argument("--net", action="append", default=[])
    parser.add_argument("--limit", type=int, default=6)
    parser.add_argument("--out", required=True, type=Path)
    a = parser.parse_args(argv)
    try:
        if not 1 <= a.limit <= 30:
            raise ValueError("limit must be 1..30")
        raw = a.source.read_bytes()
        old = a.before.read_bytes() if a.before else None
        report = inspect(raw, a.source_unit, old, a.min_via_hole_mm, a.min_via_diameter_mm, a.uncertainty_mm)
        summary = brief(report, a.net, a.limit)
        if a.source.read_bytes() != raw or (a.before and a.before.read_bytes() != old):
            raise ValueError("Source receipt changed during processing")
        with a.out.open("x", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, allow_nan=False, indent=2)
        print(json.dumps(summary, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
        return 1 if summary["status"] != "INVENTORY" else 0
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError, OSError, CliError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
