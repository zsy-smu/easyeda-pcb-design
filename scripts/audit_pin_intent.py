"""Check explicit electrical intent against native EasyEDA or normalized logical netlists."""
from collections import Counter, defaultdict
from pcb_study import check, key, num, run
from compare_netlists import normalize


def solve(netlist, job):
    check(job["schema"] == "easyeda-pin-intent/v1" and key(job["basis"]), "Provide datasheet basis")
    data = normalize(netlist)
    net = {".".join(ep): n for ep, n in data["endpoints"].items()}
    nc = {".".join(ep) for ep, flag in data["nc"].items() if flag}
    check(len(net) == len(data["endpoints"]), "Ambiguous dotted pin names")
    check(isinstance(job["pins"], dict) and job["pins"], "Supply required pins")
    faults, review, drivers = [], [], defaultdict(list)
    counts = Counter(n for n in net.values() if n is not None)

    def issue(code, p, **info):
        faults.append(dict(code=code, pin=p, net=net.get(p), **info))

    def expect(p, target):
        if key(p) not in net:
            issue("missing", p)
        elif net[p] != key(target):
            issue("wrongNet", p, expected=target)

    for p, target in job["pins"].items():
        if target is None:
            if p not in nc or net.get(p) is not None:
                issue("expectedNC", p)
        else:
            expect(p, target)
    rails, grounds = [set(map(key, job[k])) for k in ("rails", "grounds")]
    check(rails and grounds and not rails & grounds, "Overlapping power and ground declaration")
    for label, pins in job["exclusiveOutputs"].items():
        check(key(label) and isinstance(pins, list) and pins, "Declare output pins by function")
        for p in pins:
            if net.get(p) is None or counts[net[p]] < 2:
                issue("floatingOutput", p)
            else:
                drivers[net[p]].append(p)
                if net[p] in grounds:
                    issue("outputToGround", p)
    for n, pins in drivers.items():
        if len(pins) > 1:
            faults.append(dict(code="driverConflict", pins=pins, net=n))
    for pins in job["isolatedPins"]:
        check(len(pins) >= 2 and len(set(pins)) == len(pins), "Declare different pins")
        seen = {}
        for p in pins:
            if net.get(p) is None:
                issue("unconnected", p)
            elif net[p] in seen:
                issue("shortedNodes", p, other=seen[net[p]])
            else:
                seen[net[p]] = p
    estimates = []
    for reg in job["dividers"]:
        fb, en, high, low = [key(reg[s]) for s in ("fb", "en", "outNet", "gndNet")]
        check(high in rails and low in grounds and fb != en, "Invalid divider declarations")
        tap = net.get(fb)
        if not tap or tap in rails | grounds:
            issue("feedbackOpenOrShort", fb)
        refs = set()
        for branch, endpoint in [("upper", high), ("lower", low)]:
            a, b = reg[branch]["pins"]
            ref = a.rsplit(".", 1)[0]
            check(ref == b.rsplit(".", 1)[0] and a != b and ref not in refs and
                  {i for i in net if i.rsplit(".", 1)[0] == ref} == {a, b}, "Check resistor identity")
            refs.add(ref)
            if tap is None or tap == endpoint or {net[a], net[b]} != {tap, endpoint}:
                issue("dividerPath", fb, branch=branch, pins=[a, b])
        if net.get(en) is None or counts[net[en]] < 2 or net[en] != key(reg["enableNet"]):
            issue("enableFloatingOrWrongNet", en)
        elif not any(net.get(pin) == net[en] and pin != en for pin in reg["enableSources"]):
            review.append(dict(code="enableBiasUnproved", pin=en))
        a, b = (num(reg[s]["ohms"], positive=True) for s in ("upper", "lower"))
        value = num(reg["vrefV"], positive=True)*(1+a/b)
        estimates.append(dict(pin=fb, nominalV=value))
        if abs(value-num(reg["targetV"], positive=True)) > num(reg["allowedErrorV"])+1e-9:
            issue("nominalDivider", fb, nominalV=value)
    for p, n in net.items():
        if (n is None and p not in nc) or (n is not None and counts[n] == 1):
            review.append(dict(code="isolatedPin", pin=p, net=n))
    return dict(status="FAIL" if faults else "HOLD" if review else "PASS", errors=faults, review=review,
                nominal=estimates, scope="Declared pin roles and passive two-resistor dividers only. "
                "No inferred part values, internal bias, tolerance, stability, timing or transient validation.")


if __name__ == "__main__":
    raise SystemExit(run(__doc__, ("netlist", "job"), solve))
