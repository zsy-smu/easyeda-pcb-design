"""Check explicit per-net layer, via and trace-width requirements against 356A."""
import math

from audit_ipc356 import UNIT, read_ipc, compare
from pcb_study import check, key, num, run


def mm(pt):
    return [v*UNIT for v in pt]


def solve(spec, text, rules):
    ipc = read_ipc(text)
    logical = compare(spec, ipc)
    check(logical["status"] == "PASS", "Resolve pin differences before matching net classes")
    check(set(rules) == {"schema", "copperLayers", "nets"} and
          rules["schema"] == "easyeda-ipc-constraints/v1", "Wrong rule schema")
    n = rules["copperLayers"]
    check(type(n) is int and 1 <= n <= 32 and rules["nets"], "Invalid layer count or empty rules")
    if "board" in spec and "layers" in spec["board"]:
        check(spec["board"]["layers"] == n, "Spec layer count mismatch")
    rows = []
    for name, rule in rules["nets"].items():
        check(name in spec["nets"] and {"basis"} < set(rule) <=
              {"basis", "allowedLayers", "maxVias", "minWidthMm", "nominalWidthMm"},
              "Specify physical limits and basis for " + name)
        check({"allowedLayers", "maxVias", "minWidthMm"} & set(rule), "No hard rule " + name)
        source = key(rule["basis"])
        net = logical["renames"].get(name, name)
        tracks = [t for t in ipc["tracks"] if t["net"] == net]
        via = [mm(v["xy"]) for v in ipc["vias"] if v["net"] == net]
        observed = sorted({t["layer"] for t in tracks})
        check(all(1 <= i <= n for i in observed), "Unknown layer " + name)
        violations, segments, notes = [], [], []
        if not tracks:
            violations.append("noTraceEvidence")
        if "allowedLayers" in rule:
            allowed = rule["allowedLayers"]
            check(isinstance(allowed, list) and allowed and
                  all(type(i) is int and 1 <= i <= n for i in allowed), "Invalid allowed layers")
            if set(observed)-set(allowed):
                violations.append("layer")
        if "maxVias" in rule:
            limit = rule["maxVias"]
            check(type(limit) is int and limit >= 0, "Invalid via count")
            if len(via) > limit:
                violations.append("viaCount")
        floor = num(rule["minWidthMm"], positive=True) if "minWidthMm" in rule else None
        nominal = num(rule["nominalWidthMm"], positive=True) if "nominalWidthMm" in rule else None
        for t in tracks:
            width = t["width"]*UNIT
            length = sum(map(math.dist, t["xy"], t["xy"][1:]))*UNIT
            segments.append(dict(layer=t["layer"], widthMm=width, lengthMm=length,
                                 startMm=mm(t["xy"][0]), endMm=mm(t["xy"][-1])))
            if floor and width < floor-1e-9:
                violations.append("width")
            if nominal and width < nominal-1e-9:
                notes.append("belowNominalWidth")
        rows.append(dict(net=name, exported=net, basis=source, layers=observed, viaCentersMm=via,
                         violations=sorted(set(violations)), review=sorted(set(notes)), traces=segments))
    fail = any(r["violations"] for r in rows)
    return dict(status="FAIL" if fail else "HOLD" if any(r["review"] for r in rows) else "PASS",
                results=rows, scope="Explicit trace records only. IPC ordinals start at 1. "
                "Widths include pad entries. Pours, parallel paths, barrel plating, current sharing "
                "and effective copper necks are not established by this measurement.")


if __name__ == "__main__":
    raise SystemExit(run(__doc__, ("spec", "ipc", "rules"), solve))
