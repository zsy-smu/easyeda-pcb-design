"""Shared strict offline I/O for case studies. Never clobber an existing output."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import sys

from compare_netlists import parse_json


def check(condition, message):
    if not condition:
        raise ValueError(message)


def num(value, minimum=0, positive=False):
    check(type(value) in (float, int) and math.isfinite(value) and value >= minimum
          and (not positive or value > 0), "Out-of-range number: %r" % value)
    return float(value)


def key(value):
    check(isinstance(value, str) and value and value.strip() == value, "Invalid label")
    return value


def run(description, fields, solve, *, binary=()):
    cli = argparse.ArgumentParser(description=description)
    for field in fields:
        cli.add_argument(field, type=Path)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    try:
        paths = {k: getattr(args, k) for k in fields}
        data = {k: p.read_bytes() for k, p in paths.items()}
        doc = {k: v if k in binary else v.decode("utf-8-sig") for k, v in data.items()}
        result = solve(*(v if k in binary or k == "ipc" else parse_json(v) for k, v in doc.items()))
        check(all(paths[k].read_bytes() == v for k, v in data.items()), "Input changed during study")
        result["sha256"] = {k: hashlib.sha256(v).hexdigest() for k, v in data.items()}
        body = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False)
        args.out.parent.mkdir(exist_ok=True, parents=True)
        with args.out.open("x", encoding="utf-8") as f:
            f.write(body + "\n")
        print(result["status"])
        return 0 if result["status"] in ("PASS", "CANDIDATE", "RETAINED") else 1
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OSError,
            OverflowError, ZeroDivisionError, RecursionError, ImportError) as exc:
        print("Invalid or unsupported input:", exc, file=sys.stderr)
        return 2
