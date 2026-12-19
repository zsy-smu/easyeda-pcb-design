"""Screen a resistive, hysteretic overvoltage disconnect with optional independent bias."""
from itertools import product
import math

from pcb_study import check, key, num, run


def window(values, size=2):
    check(isinstance(values, list) and len(values) == size, "Wrong interval length")
    values = [num(v) for v in values]
    check(values == sorted(values), "Interval must be ordered")
    return values


def span(values):
    values = list(values)
    check(all(math.isfinite(v) for v in values), "Non-finite result")
    return [min(values), max(values)]


def solve(job):
    required = {"schema", "basis", "senseNet", "pinNet", "riseV", "fallV", "leakageAbsUA",
                "upper", "lower", "bias", "operatingSenseV", "modelSenseV",
                "allowedPinV", "recoverAtV", "latestTripV"}
    check(set(job) == required and job["schema"] == "easyeda-ovlo/v1", "Expected easyeda-ovlo/v1")
    basis = key(job["basis"])
    sense, pin = key(job["senseNet"]), key(job["pinNet"])
    check(sense != pin, "Sense rail and tap must differ")
    rise, fall = (window(job[k], 3) for k in ("riseV", "fallV"))
    check(0 < fall[0] and fall[-1] < rise[0], "Need disjoint positive hysteresis bands")
    leak = num(job["leakageAbsUA"]) * 1e-6
    lo, hi = window(job["operatingSenseV"])
    low, high = window(job["modelSenseV"])
    vmin, vmax = window(job["allowedPinV"])
    recovery, ceiling = num(job["recoverAtV"]), num(job["latestTripV"])
    check(low <= lo <= recovery <= hi < ceiling <= high and vmin < vmax, "Inconsistent voltage limits")
    refs = set()

    def resistor(spec):
        check(set(spec) == {"ref", "ohm", "tolerancePct"}, "Specify resistor, ohm and tolerancePct")
        ref = key(spec["ref"])
        r, tol = num(spec["ohm"], positive=True), num(spec["tolerancePct"]) / 100
        check(ref not in refs and tol < 1, "Duplicate part or invalid tolerance")
        refs.add(ref)
        return [r * (1 - tol), r, r * (1 + tol)]

    ru, rd = resistor(job["upper"]), resistor(job["lower"])
    bias = job["bias"]
    feed = None
    if bias is not None:
        check(set(bias) == {"net", "resistor", "voltageV", "shunt"} and
              key(bias["net"]) not in (sense, pin), "Bias needs a separate bounded source")
        rb = resistor(bias["resistor"])
        vb = window(bias["voltageV"], 3)
        shunt = bias["shunt"]
        if shunt is not None:
            check(set(shunt) == {"feedV", "feedResistor", "allowedMA"}, "Unexpected shunt inputs")
            feed = resistor(shunt["feedResistor"])
            supply, allowed = window(shunt["feedV"]), window(shunt["allowedMA"])
            check(0 < allowed[0] < allowed[1], "Provide a regulated current interval")
    else:
        vb, rb = [0.0], [None]

    # Positive leakage flows into the IC. With independent sources each result
    # is monotonic or linear-fractional in each varying parameter separately.
    # Evaluate each threshold over its own extremes instead of double counting.
    def transfer(u, d, b, v, i):
        ratio = u / b if b is not None else 0
        gain = 1 + u / d + ratio
        offset = u * i - v * ratio
        return gain, offset

    g, off = transfer(ru[1], rd[1], rb[len(rb) // 2], vb[len(vb) // 2], 0)
    nominal = {"tripV": g * rise[1] + off, "releaseV": g * fall[1] + off}
    trips, releases, pins, currents = [], [], [], []
    for u, d, b, v, i in product(ru[::2], rd[::2], rb[::2], vb[::2], (-leak, leak)):
        gain, offset = transfer(u, d, b, v, i)
        trips.extend(gain * t + offset for t in rise[::2])
        releases.extend(gain * t + offset for t in fall[::2])
        for vs in (low, high):
            tap = (vs - offset) / gain
            pins.append(tap)
            if feed:
                currents.extend(1000 * ((vin - v) / r - (v - tap) / b)
                                for vin, r in product(supply, feed[::2]))
    cut, release, at_pin = span(trips), span(releases), span(pins)
    margins = {"tripAboveOperatingV": cut[0] - hi, "releaseAboveRecoveryV": release[0] - recovery,
               "tripBelowCeilingV": ceiling - cut[1],
               "pinAboveLowerLimitV": min(at_pin[0], fall[0]) - vmin,
               "pinBelowUpperLimitV": vmax - max(at_pin[1], rise[-1])}
    if feed:
        imin, imax = span(currents)
        margins.update(shuntAboveMinMA=imin-allowed[0], shuntBelowMaxMA=allowed[1]-imax)
    violations = [name for name, margin in margins.items() if margin <= 1e-12]
    return dict(schema="easyeda-ovlo-report/v1", status="FAIL" if violations else "PASS",
                basis=basis, senseNet=sense, pinNet=pin, resistors=sorted(refs), nominal=nominal,
                tripV=cut, releaseV=release, pinV=at_pin, combinationsPerThreshold=len(trips),
                shuntMA=span(currents) if currents else None, margins=margins, violations=violations,
                scope="Static independent ranges. Conditional on pin and bias limits. No netlist, "
                      "tolerance tracking, shared bias loads, delay, fault energy or hardware proof.")


if __name__ == "__main__":
    raise SystemExit(run(__doc__, ("job",), solve))
