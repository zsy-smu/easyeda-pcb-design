"""Reproject supplier CPL rows to physical numbered PCB pads and audit sourcing changes."""
import csv
import io
import math
from check_copper_connectivity import number
from pcb_study import check, key, num, run

FIELDS = ["Ref", "Side", "Xmm", "Ymm", "Rotation", "MPN"]
EVIDENCE = ("package", "pinMap", "ratings", "function", "lifecycle", "supply", "approval")


def solve(board, job, cpl):
    check(job["schema"] == "easyeda-cpl/v1" and board["unit"] == "mm" and
          key(board["sourceRevision"]) == job["sourceRevision"] and key(board["pcbUuid"]) == job["pcbUuid"],
          "Use a revision-bound assembly export")
    check(job["coordinates"] == "board-xy-ccw" and job["bottomMirror"] in ("x", "y", "none"),
          "Supply calibrated board coordinates and bottom convention")
    tol = num(job["toleranceMm"], positive=True)
    parts = job["parts"]
    refs = {key(p["ref"]): i for i, p in board["placements"].items()}
    check(len(refs) == len(board["placements"]) and parts and set(refs) == set(parts) | set(job["excluded"])
          and not set(parts) & set(job["excluded"]) and all(key(v) for v in job["excluded"].values()),
          "Explicitly account for every excluded reference")
    rows = csv.DictReader(io.StringIO(cpl.decode("utf-8-sig")))
    check(rows.fieldnames == FIELDS, "Use Ref,Side,Xmm,Ymm,Rotation,MPN in this order")
    failed, review, seen, measurements = [], [], set(), []
    for row in rows:
        ref = key(row["Ref"])
        check(ref not in seen and None not in row, "Duplicate or malformed CPL record")
        seen.add(ref)
        if ref not in parts:
            failed.append(dict(ref=ref, code="unexpectedPlacement"))
            continue
        spec, cid = parts[ref], refs[ref]
        side = row["Side"]
        check(side in ("Top", "Bottom"), "Unrecognized side")
        if board["placements"][cid]["layer"] != (1 if side == "Top" else 2):
            failed.append(dict(ref=ref, code="side"))
        pads = [p for p in board["copper"] if p["kind"] == "pad" and p.get("componentId") == cid]
        actual = {str(p["pin"]): (p["x"], p["y"]) for p in pads}
        offsets = spec["localPinsMm"]
        pin1 = key(spec["pin1"])
        check(len(actual) == len(pads) >= 2 and set(actual) == set(offsets) and pin1 in actual,
              "Complete supplier zero-angle pad map required for "+ref)
        x, y, angle = [number(float(row[k])) for k in ("Xmm", "Ymm", "Rotation")]
        theta = math.radians(angle+number(spec["zeroCorrectionDeg"]))
        delta, coords = {}, {}
        for pin, pt in offsets.items():
            a, b = map(number, pt)
            if side == "Bottom":
                if job["bottomMirror"] == "x":
                    a = -a
                elif job["bottomMirror"] == "y":
                    b = -b
            projected = (x+a*math.cos(theta)-b*math.sin(theta), y+a*math.sin(theta)+b*math.cos(theta))
            coords[pin] = projected
            delta[pin] = math.dist(actual[pin], projected)
        measurements.append(dict(ref=ref, pin1Mm=coords[pin1], worstErrorMm=max(delta.values())))
        if max(delta.values()) > tol:
            failed.append(dict(ref=ref, code="pin1" if delta[pin1] > tol else "orientationOrPosition",
                               pin=pin1 if delta[pin1] > tol else max(delta, key=delta.get)))
        if min(math.dist(pt, actual[pin1]) for k, pt in actual.items() if k != pin1) <= 2*tol:
            review.append(dict(ref=ref, code="ambiguousTolerance"))
        mpn = key(row["MPN"])
        if mpn != key(spec["lockedMpn"]):
            proof = spec["alternates"].get(mpn, {})
            missing = [k for k in EVIDENCE if not isinstance(proof.get(k), str) or
                       proof[k].strip().lower() in ("", "?", "pending", "unknown", "tbd", "待查")]
            if missing:
                review.append(dict(ref=ref, code="substitution", mpn=mpn, missing=missing))
    failed.extend(dict(ref=ref, code="missingPlacement") for ref in sorted(set(parts)-seen))
    return dict(status="FAIL" if failed else "HOLD" if review else "PASS", errors=failed, review=review,
                measured=measurements, scope="Pin geometry and evidence completeness only. Check physical tape "
                "orientation, manufacturer documents, approval validity and stock separately.")


if __name__ == "__main__":
    raise SystemExit(run(__doc__, ("board", "job", "cpl"), solve, binary=("cpl",)))
