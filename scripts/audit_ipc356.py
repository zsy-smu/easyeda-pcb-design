"""Compare independent logical pin groups to EasyEDA IPC-D-356A (CUST 0)."""
from collections import Counter, defaultdict
import re

from pcb_study import check, key, run

UNIT = 0.00254  # mm per 0.1 mil, observed CUST 0 format


def read_ipc(text):
    pads, vias, tracks = [], [], []
    aliases, headers = {}, {}
    lines = text.strip().splitlines()
    check(lines and lines[-1].strip() == "999", "No 999 terminator")
    current = None
    for index, raw in enumerate(lines[:-1], 1):
        code, line = raw[:3], raw.rstrip()
        if code != "078":
            current = None
        if not line:
            continue
        if code == "C  ":
            if " replaces " in line:
                a, b = line[3:].strip().split(" replaces ")
                check(a not in aliases and not pads, "Repeated or late substitution")
                aliases[key(a)] = key(b)
        elif code == "P  ":
            name, *words = line[3:].split()
            check(name not in headers and not pads, "Repeated or late header")
            headers[name] = " ".join(words)
        elif code in {"317", "327"}:
            check(line[26] == "-", "Missing pin delimiter")
            net, ref, pin = line[3:20].strip(), line[20:26].strip(), line[27:31].strip()
            match = re.fullmatch(
                r" (?:D(\d{4})|     )PA(\d\d)X([ +\-]\d{6})Y([ +\-]\d{6})"
                r"X(\d{4})Y(?:(\d{4})R(\d{3})|        ) S(\d)", line[31:])
            check(match, f"Unsupported pad syntax at {index}")
            drill, layer, x, y, w, h, rot, _ = match.groups()
            layer = int(layer)
            check((code == "317") == (layer == 0) == bool(drill), "Unexpected pad/drill")
            check(int(w) > 0 and int(h or w) > 0, "Empty pad")
            pad = dict(net=key(net), layer=layer, xy=(int(x), int(y)), width=int(w),
                       height=int(h or w), angle=int(rot or 0), drill=int(drill or 0))
            if ref == "VIA" and not pin and not layer:
                vias.append(pad)
            else:
                check("." not in ref and "." not in pin and pin not in aliases.values(),
                      "Ambiguous physical pad key")
                pad["pin"] = key(ref) + "." + key(aliases.get(pin, pin))
                pads.append(pad)
        elif code == "378" or code == "078":
            if code == "378":
                m = re.fullmatch(r"378(\S+)\s+L(\d+) X(\d+)\s+(.+)", line)
                check(m, f"Unsupported route syntax at {index}")
                name, layer, width, tail = m.groups()
                check(int(width) and int(layer), "Invalid line width or layer")
                current = dict(net=name, layer=int(layer), width=int(width), xy=[])
                tracks.append(current)
            else:
                check(current is not None, "Orphan 078 route continuation")
                tail = line[3:]
            pts = current["xy"]
            for token in tail.split():
                match = re.fullmatch(r"(?:X([+-]?\d+))?(?:Y([+-]?\d+))?", token)
                check(match and (pts or all(match.groups())), "Bad route coordinate " + token)
                pt = tuple(int(v) if v else pts[-1][i] for i, v in enumerate(match.groups()))
                if not pts or pt != pts[-1]:
                    pts.append(pt)
        else:
            check(code == "389", f"Unsupported IPC record {index} {code!r}")
    check(headers.get("UNITS") == "CUST 0" and headers.get("VER") == "IPC-D-356A",
          "Require IPC-D-356A, CUST 0")
    check(pads and all(len(t["xy"]) >= 2 for t in tracks), "Missing pads or incomplete path")
    return dict(pads=pads, vias=vias, tracks=tracks)


def expected(spec):
    groups = spec["nets"]
    check(groups and isinstance(groups, dict) and "N/C" not in groups, "Invalid nets")
    pins = {}
    for net, members in [*groups.items(), ("N/C", spec["noConnect"])]:
        check(isinstance(members, list) and (net == "N/C" or members), "Explicit pin list required")
        for pin in members:
            check(re.fullmatch(r"[^\s.]+\.[^\s.]+", pin) and pin not in pins, "Bad/repeated pin " + pin)
            pins[pin] = key(net)
    if "parts" in spec:
        refs = [key(p["ref"]) for p in spec["parts"]]
        check(len(set(refs)) == len(refs) and set(refs) == {p.split(".")[0] for p in pins},
              "Part and pin inventories differ")
    return pins


def compare(spec, layout):
    want, actual, conflicts = expected(spec), {}, []
    counts = Counter()
    for item in layout["pads"]:
        pin, net = item["pin"], item["net"]
        counts[pin] += 1
        if actual.setdefault(pin, net) != net:
            conflicts.append(pin)
    by_net = defaultdict(set)
    for pin, net in actual.items():
        by_net[net].add(pin)
    aliases, different, splits, merges = {}, [], {}, {}
    for name, members in spec["nets"].items():
        found = {actual[p] for p in members if p in actual}
        if len(found) == 1 and "N/C" not in found and by_net[next(iter(found))] == set(members):
            out = next(iter(found))
            if name != out:
                aliases[name] = out
        else:
            different.append(name)
            if len(found) > 1:
                splits[name] = sorted(found)
    for name, members in by_net.items():
        sources = {want[p] for p in members if p in want}
        if name != "N/C" and len(sources) > 1:
            merges[name] = sorted(sources)
    count_issues = {}
    for pin, count in spec.get("physicalCounts", {}).items():
        check(pin in want and type(count) is int and count > 0, "Invalid pad multiplicity")
        if counts[pin] != count:
            count_issues[pin] = [count, counts[pin]]
    errors = dict(physicalCounts=count_issues, conflictingPads=sorted(set(conflicts)), missing=sorted(want.keys()-actual.keys()),
                  extra=sorted(actual.keys()-want.keys()), splits=splits, merges=merges,
                  unequalGroups=sorted(different), ncChanged=sorted(set(spec["noConnect"]) ^ by_net["N/C"]))
    return dict(status="FAIL" if any(errors.values()) else "PASS", errors=errors, renames=aliases,
                parts=len({p.split(".")[0] for p in actual}), physicalPads=sum(counts.values()),
                repeatedPhysicalPads={p: n for p, n in counts.items() if n > 1},
                logicalPins=len(actual), connectedPins=len(actual)-len(by_net["N/C"]),
                ncPins=len(by_net["N/C"]), netGroups=len(by_net)-1,
                scope="Logical pin partitions including N/C. Review renames and repeated pad counts. "
                      "No claim about physical continuity, BOM, drill or Gerber.")


def solve(spec, text):
    return compare(spec, read_ipc(text))


if __name__ == "__main__":
    raise SystemExit(run(__doc__, ("spec", "ipc"), solve))
