"""Account for series power-path ratings, voltage drop and I²R loss."""
import argparse
import math
from pathlib import Path
import sys

from check_copper_connectivity import number
from check_layout import load_document, write_report
from check_project_handoff import InputError
from plan_group_placement import indexed

INPUT = "easyeda-power-path-input/v1"
SCHEMA = "easyeda-power-path-report/v1"


def ohms(stage, rho):
    kind = stage["kind"]
    if kind == "trace":
        length = number(stage["lengthMm"], True) * 1e-3
        area = number(stage["minimumWidthMm"], True) * number(stage["minCopperUm"], True) * 1e-9
        return rho * length / area
    if kind == "viaBank":
        length = number(stage["barrelLengthMm"], True) * 1e-3
        diameter = number(stage["finishedHoleMm"], True) * 1e-3
        thickness = number(stage["minPlatingUm"], True) * 1e-6
        count = stage["viaCount"]
        sharing = number(stage["effectiveViaCount"], True)
        if type(count) is not int or not 1 <= sharing <= count:
            raise InputError("Via count and effective count must satisfy 1 <= effective <= physical")
        return rho * length / (math.pi * thickness * (diameter + thickness) * sharing)
    if kind == "part":
        value = stage.get("resistanceMilliOhm")
        return None if value is None else number(value, True) / 1000
    raise InputError(f"Unsupported power element kind: {kind}")


def audit(spec):
    if spec.get("schema") != INPUT or not spec.get("sourceRevision"):
        raise InputError(f"Expected {INPUT} and sourceRevision")
    paths = indexed(spec["paths"])
    if not paths:
        raise InputError("Explicit series paths are required")
    reports = []
    for pid, path in paths.items():
        current = number(path["currentA"], True)
        copper_temp = number(path["copperTempC"])
        if not -50 <= copper_temp <= 175:
            raise InputError("Use a documented copper temperature in the model range [-50,175] C")
        rho = 1.724e-8 * (1 + .00393 * (copper_temp - 20))
        stages = indexed(path["stages"])
        if not stages:
            raise InputError(f"{pid}: a path needs stages")
        rows, violations, pending = [], [], []
        for ident, stage in stages.items():
            resistance = ohms(stage, rho)
            rating = stage.get("ratingA")
            basis = stage.get("ratingBasis")
            if rating is None:
                pending.append(dict(id=ident, issue="rating_unknown"))
            else:
                rating = number(rating, True)
                if not isinstance(basis, str) or not basis.strip():
                    raise InputError(f"{ident}: a stated rating needs its source and conditions")
                if current > rating:
                    violations.append(dict(id=ident, issue="current_exceeds_rating", currentA=current, ratingA=rating))
            if resistance is None:
                pending.append(dict(id=ident, issue="resistance_unknown"))
            rows.append(dict(id=ident, kind=stage["kind"], ratingA=rating, ratingBasis=basis,
                             resistanceMilliOhm=None if resistance is None else 1000 * resistance,
                             lossW=None if resistance is None else current * current * resistance))
        known = [row for row in rows if row["ratingA"] is not None]
        weakest = min(known, key=lambda row: row["ratingA"]) if known else None
        partial_r = sum(row["resistanceMilliOhm"] or 0 for row in rows)
        complete = all(row["resistanceMilliOhm"] is not None for row in rows)
        partial_drop = current * partial_r
        if "maxDropMv" in path:
            limit = number(path["maxDropMv"], True)
            if partial_drop > limit:
                violations.append(dict(id=pid, issue="known_drop_exceeds_limit", limitMv=limit, knownDropMv=partial_drop))
        reports.append(dict(id=pid, status="FAIL" if violations else "INCOMPLETE" if pending else "PASS",
                            currentA=current, copperTempC=copper_temp, stages=rows,
                            weakestKnownRatedStage=weakest["id"] if weakest else None,
                            weakestKnownRatingA=weakest["ratingA"] if weakest else None,
                            knownDropMv=partial_drop, totalDropMv=partial_drop if complete else None,
                            totalOhmicLossW=current * partial_drop / 1000 if complete else None,
                            findings=violations, pending=pending))
    statuses = {row["status"] for row in reports}
    status = "FAIL" if "FAIL" in statuses else "INCOMPLETE" if "INCOMPLETE" in statuses else "PASS"
    return dict(schema=SCHEMA, sourceRevision=spec["sourceRevision"], status=status, paths=reports,
                scope="Steady series paths and stated ratings. No temperature-rise, fault, inrush or impulse certification.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    try:
        spec, fingerprint = load_document(args.input)
        result = audit(spec)
        if load_document(args.input)[1] != fingerprint:
            raise InputError("Input changed during power audit")
        write_report(args.out, result, [args.input])
        print(result["status"])
        return 0 if result["status"] == "PASS" else 1
    except (ValueError, TypeError, KeyError, OSError, AttributeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
