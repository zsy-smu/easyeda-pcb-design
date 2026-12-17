"""DC shared-feed and multi-output corner study. Never executes external SPICE."""
import math
from pcb_study import check, key, num, run


def exact(obj, names):
    check(isinstance(obj, dict) and set(obj) == set(names.split()), "Expected fields " + names)


def record(case):
    exact(case, "name basis sourceV maxInputA series stage loads")
    key(case["basis"])
    source = num(case["sourceV"], positive=True)
    imax = num(case["maxInputA"], positive=True)
    items, stage, loads = case["series"], case["stage"], case["loads"]
    check(isinstance(items, list) and isinstance(loads, list) and items and loads,
          "Explicit feed and loads required")
    names, amps, near = set(), [], []
    for x in items + loads:
        name = key(x["name"])
        check(name not in names, "Duplicate element " + name)
        names.add(name)
        num(x["ohm"])
    for r in items:
        exact(r, "name ohm")
    for load in loads:
        exact(load, "name ohm amp minV maxV maxA")
        amps.append(num(load["amp"]))
        check(num(load["minV"]) <= num(load["maxV"], positive=True), "Inverted voltage range")
        num(load["maxA"], positive=True)
    current = math.fsum(amps)
    resistance = math.fsum(r["ohm"] for r in items)
    kind = stage["kind"]
    check(kind in ("direct", "linear", "regulated"), "Unsupported regulator")
    fields = "kind minInV maxInV"
    if kind != "direct":
        fields += " setV iqA " + ("efficiency" if kind == "regulated" else "dropoutV")
    exact(stage, fields)
    minimum = num(stage["minInV"])
    maximum = num(stage["maxInV"], positive=True)
    check(minimum <= maximum, "Inverted stage limits")
    q = num(stage["iqA"]) if kind != "direct" else 0.0
    target = num(stage["setV"], positive=True) if kind != "direct" else 0
    issues = []
    result = dict(name=key(case["name"]), basis=case["basis"], issues=issues, outputA=current)
    # A fixed efficiency converter presents a constant input power plus Iq.
    # Solve V^2 - (Vs-R*Iq)*V + R*Pout/eta = 0 on the upper-voltage branch.
    if kind == "regulated":
        eta = num(stage["efficiency"], positive=True)
        check(eta <= 1, "Efficiency must be a fraction")
        demand = target*current/eta
        v0 = source-resistance*q
        discr = v0*v0-4*resistance*demand
        if v0 <= 0 or discr <= 0:
            issues.append("No positive high-voltage branch with static margin")
            return result
        vin = (v0+math.sqrt(discr))/2
        iin, vout = q+demand/vin, target
    else:
        iin = current+q
        vin = source-resistance*iin
        vout = vin if kind == "direct" else min(target, vin-num(stage["dropoutV"]))
        if kind == "linear" and vout < target-1e-10:
            issues.append("Dropout")
    if vin <= 0 or vout <= 0:
        issues.append("Nonpositive headroom")
        return result
    if iin > imax+1e-10:
        issues.append("Input current")
    if not minimum-1e-10 <= vin <= maximum+1e-10:
        issues.append("Stage input range")
    feed = []
    v = source
    for r in items:
        v -= iin*r["ohm"]
        feed.append(dict(name=r["name"], dropV=iin*r["ohm"], downstreamV=v, lossW=iin**2*r["ohm"]))
    for item in loads:
        amps_i, ohm = item["amp"], item["ohm"]
        out = vout-amps_i*ohm
        near.append(dict(name=item["name"], voltageV=out, dropV=amps_i*ohm,
                         lossW=ohm*amps_i**2, marginV=out-item["minV"], currentA=amps_i))
        if out <= 0 or not item["minV"]-1e-10 <= out <= item["maxV"]+1e-10:
            issues.append(item["name"]+" voltage")
        if amps_i > item["maxA"]+1e-10:
            issues.append(item["name"]+" current")
    check(math.isclose(vin, v, rel_tol=1e-9, abs_tol=1e-10), "DC balance error")
    result.update(inputA=iin, inputMarginA=imax-iin, stageInV=vin, stageOutV=vout,
                  stageLossW=vin*iin-vout*current, series=feed, loads=near)
    # Numeric, fixed identifiers only. No user-supplied SPICE statements or paths.
    deck = ["* DC cross-check. Load numbers follow input order.", f"Vsrc src 0 {source:.15g}"]
    deck.append(f"Rfeed src vin {resistance:.15g}" if resistance else "Vfeed src vin 0")
    if kind == "regulated":
        deck += [f"Vreg bus 0 {target:.15g}",
                 f"Binput vin 0 I={q:.15g}-V(bus)*I(Vreg)/({eta:.15g}*max(V(vin),1e-12))",
                 f".nodeset V(vin)={source:.15g}"]
    elif kind == "linear":
        deck += [f"Breg bus 0 V=min({target:.15g},V(vin)-{stage['dropoutV']:.15g})",
                 f"Iinput vin 0 {iin:.15g}"]
    else:
        deck.append("Vlink vin bus 0")
    for i, load in enumerate(loads, 1):
        deck += [f"R{i} bus p{i} {load['ohm']:.15g}" if load["ohm"] else f"V{i} bus p{i} 0",
                 f"I{i} p{i} 0 {load['amp']:.15g}"]
    deck += [".op", ".end"]
    result["spiceDeck"] = "\n".join(deck)+"\n"
    return result


def solve(job):
    exact(job, "schema cases")
    check(job["schema"] == "easyeda-dc-study/v1" and isinstance(job["cases"], list)
          and job["cases"], "Require explicit DC corners")
    rows = [record(c) for c in job["cases"]]
    check(len({r["name"] for r in rows}) == len(rows), "Repeated case")
    return dict(status="FAIL" if any(r["issues"] for r in rows) else "PASS", cases=rows,
                scope="Analytical DC limits only. Series resistances include return. "
                      "Regulation is conditional. No current limiting, reverse path, startup, "
                      "transient, stability, thermal or hardware proof. Decks generated, not run.")


if __name__ == "__main__":
    raise SystemExit(run(__doc__, ("job",), solve))
