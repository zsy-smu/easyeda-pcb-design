"""Compare selected manufacturing ZIP members within declared change regions."""
import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import sys
from zipfile import BadZipFile, ZipFile

from build_ground_plane import polygon
from check_copper_connectivity import geometry_dependency, number, render_gerber
from check_layout import load_document, write_report
from check_project_handoff import InputError
from plan_group_placement import indexed

INPUT = "easyeda-cam-delta-input/v1"
SCHEMA = "easyeda-cam-delta-report/v1"
NUMERIC_AREA_FLOOR_MM2 = 1e-10


def members(blob, names):
    with ZipFile(BytesIO(blob)) as archive:
        entries = archive.infolist()
        if len(entries) > 10000 or sum(e.file_size for e in entries) > 512 * 1024 * 1024:
            raise InputError("CAM archive exceeds inventory budget")
        if len({e.filename.casefold().replace("\\", "/") for e in entries}) != len(entries):
            raise InputError("CAM archive has duplicate or aliased names")
        if not set(names).issubset(archive.namelist()):
            raise InputError("Missing explicitly mapped CAM member")
        return {name: archive.read(name) for name in names}


def audit(before, after, contract):
    geometry_dependency()
    from shapely.ops import unary_union

    if contract.get("schema") != INPUT or contract.get("frame") != "gerber" or contract.get("unit") != "mm":
        raise InputError(f"Expected {INPUT} in a common Gerber/mm coordinate frame")
    comparisons = indexed(contract["members"])
    if not comparisons:
        raise InputError("Map at least one protected member")
    starts = [entry["before"] for entry in comparisons.values()]
    ends = [entry["after"] for entry in comparisons.values()]
    if len(set(starts)) != len(starts) or len(set(ends)) != len(ends):
        raise InputError("CAM member bindings must be unique within each archive")
    original, revised = members(before, starts), members(after, ends)
    rows = []
    for ident, rule in comparisons.items():
        mode = rule["mode"]
        if mode not in ("bytes", "linearGerber"):
            raise InputError(f"{ident}: unsupported CAM comparison mode")
        old, new = original[rule["before"]], revised[rule["after"]]
        pair = dict(id=ident, before=rule["before"], after=rule["after"], mode=mode, byteEqual=old == new)
        if mode == "bytes":
            rows.append(dict(pair, passed=old == new))
            continue
        allowed = unary_union([polygon(points) for points in rule.get("allowedRegions", [])])
        allowance = number(rule["maxOutsideAreaMm2"])
        if allowance < 0:
            raise InputError(f"{ident}: negative outside area allowance")
        if old == new:
            rows.append(dict(pair, passed=True, addedAreaMm2=0, removedAreaMm2=0, outsideAreaMm2=0))
            continue
        a, _ = render_gerber(old.decode("utf-8-sig"))
        b, _ = render_gerber(new.decode("utf-8-sig"))
        added, removed = b.difference(a), a.difference(b)
        outside = added.union(removed).difference(allowed)
        outside_area = outside.area if outside.area > NUMERIC_AREA_FLOOR_MM2 else 0
        rows.append(dict(pair, passed=outside_area <= allowance, addedAreaMm2=added.area,
                         removedAreaMm2=removed.area, outsideAreaMm2=outside_area,
                         outsideBoundsMm=list(outside.bounds) if outside_area else None))
    return dict(schema=SCHEMA, passed=all(r["passed"] for r in rows), members=rows,
                beforeSha256=sha256(before).hexdigest(), afterSha256=sha256(after).hexdigest(),
                numericAreaFloorMm2=NUMERIC_AREA_FLOOR_MM2,
                scope="Mapped members only; bytes or solid linear Gerber geometry. Re-run drill, outline and connectivity checks.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("before", "after", "contract"):
        parser.add_argument(option, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    try:
        if max(args.before.stat().st_size, args.after.stat().st_size) > 128 * 1024 * 1024:
            raise InputError("CAM ZIP exceeds 128 MiB input budget")
        before, after = args.before.read_bytes(), args.after.read_bytes()
        contract, fingerprint = load_document(args.contract)
        report = audit(before, after, contract)
        if (args.before.read_bytes() != before or args.after.read_bytes() != after
                or load_document(args.contract)[1] != fingerprint):
            raise InputError("Inputs changed while comparing revisions")
        write_report(args.out, report, [args.before, args.after, args.contract])
        print("PASS" if report["passed"] else "OUTSIDE_APPROVED_CHANGE")
        return 0 if report["passed"] else 1
    except (ValueError, TypeError, KeyError, OSError, BadZipFile, AttributeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
