"""Replay a local directory of pinned board subsets, without downloading or writing a board."""
from pathlib import Path
import argparse
import hashlib
import json
import sys
from compare_netlists import parse_json
from pcb_study import check, key, num
from benchmark_board_corpus import benchmark
from plan_pair_chain import solve as route
from refine_bypass import solve as move


def run_suite(folder, suite):
    check(suite["schema"] == "easyeda-specialist-suite/v1" and suite["cases"], "Empty or unsupported suite")
    results, seen = [], {}

    def read(name):
        check(Path(name).name == name and name not in (".", "..") and ":" not in name, "Use plain file names")
        path = folder/name
        check(path.resolve().parent == folder.resolve() and not path.is_symlink(), "Outside fixture directory")
        raw = path.read_bytes()
        seen[name] = hashlib.sha256(raw).hexdigest()
        check(seen[name] == suite["sha256"][name], "Fixture drift: "+name)
        return raw

    for label, spec in suite["cases"].items():
        kind = spec["kind"]
        values = {}
        if kind == "corpus":
            r = benchmark(spec["case"], read(spec["board"]))["plan"]
            if r["status"] == "CANDIDATE":
                check(len(r["connections"]) == r["requestedEdges"] and not r["unresolved"], "Incomplete corpus result")
                values = {k: r["metrics"][k] for k in ("lengthMm", "bends", "vias")}
        else:
            check(kind in ("chain", "bypass"), "Unsupported study")
            b,j = [parse_json(read(spec[k]).decode("utf-8-sig")) for k in ("board","job")]
            r = (move if kind == "bypass" else route)(b,j)
            if kind == "bypass":
                before = r["baseline"]
                m = r["candidate"]["metrics"] if r["candidate"] else before
                exits = m["access"]["exitsDeg"]
                lost = sum(len(set(v)-set(exits[k])) for k,v in before["access"]["exitsDeg"].items())
                values = dict(totalMm=m["totalMm"], lostExits=lost, occupancy=m["access"]["blockedFraction"])
            elif r["candidate"]:
                values = dict(longestMm=max(r["candidate"]["lengthsMm"]),skewMm=r["candidate"]["skewMm"])
        bad = []
        if r["status"] not in (["CANDIDATE","RETAINED"] if kind == "bypass" else ["CANDIDATE"]):
            bad.append("incomplete")
        if not bad:
            check(values and set(values) == set(spec["max"]), "Declare all comparable metrics")
            bad += [k for k,v in values.items() if v > num(spec["max"][k])+1e-6]
        results.append(dict(name=key(label), status=r["status"], measured=values, exceeded=bad))
    check(set(seen) == set(suite["sha256"]), "Unused fixtures")
    return dict(status="HOLD" if any(r["exceeded"] for r in results) else "PASS", results=results, sha256=seen,
                scope="Fixed offline subsets under declared ceilings. A hold calls for engineering review. "
                      "Passing is not a whole-board score or an independent comparison.")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("suite",type=Path)
    p.add_argument("--out",type=Path,required=True)
    args = p.parse_args()
    try:
        raw = args.suite.read_bytes()
        result = run_suite(args.suite.parent,parse_json(raw.decode("utf-8-sig")))
        result["suiteSha256"] = hashlib.sha256(raw).hexdigest()
        args.out.parent.mkdir(parents=True,exist_ok=True)
        with args.out.open("x",encoding="utf8") as f:
            f.write(json.dumps(result,indent=2,allow_nan=False)+"\n")
        print(result["status"],len(result["results"]))
        return int(result["status"] != "PASS")
    except (OSError, ValueError, KeyError, TypeError, IndexError, ImportError, AttributeError) as exc:
        print("Invalid benchmark input:",exc,file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
