"""Grade routed geometry against declared limits and a same-revision native check."""
import math
from collections import defaultdict
from pcb_study import check, key, num, run
from check_copper_connectivity import number


def solve(board, job):
    check(job["schema"] == "easyeda-route-grade/v1" and board["unit"] == "mm" and
          (key(board["pcbUuid"]), key(board["sourceRevision"])) == (job["pcbUuid"], job["sourceRevision"])
          and key(job["basis"]) and job["limits"], "Supply revision-bound limits")
    findings, hold, results = [], [], {}
    native = job["native"]
    if native is None:
        hold.append("native evidence missing")
    else:
        check(native["sourceRevision"] == job["sourceRevision"] and native["pcbUuid"] == job["pcbUuid"]
              and key(native["evidence"]), "Stale native evidence")
        for k in ("errors", "warnings", "unrouted"):
            check(type(native[k]) is int and native[k] >= 0, "Expected native count")
            if native[k]:
                (hold if k == "warnings" else findings).append(k)
    for net, limits in job["limits"].items():
        check(key(net) and limits and set(limits) <= {"lengthMm", "vias", "bends", "acute", "non45"},
              "Declare maxima per net")
        vectors = defaultdict(list)
        vias = {h["id"] for h in board["holes"] if h.get("net") == net and h["plated"]}
        length, off, count = 0, 0, 0
        for c in board["copper"]:
            if c["net"] != net:
                continue
            if c["kind"] == "circle":
                check(c["id"]+":drill" in vias, "Unknown round copper")
                count += 1
            elif c["kind"] == "track":
                face, = c["layers"]
                pts = [tuple(map(number, p)) for p in c["points"]]
                check(len(pts) >= 2 and face in board["copperLayers"], "Empty track or invalid face")
                for a, b in zip(pts, pts[1:]):
                    dx, dy = b[0]-a[0], b[1]-a[1]
                    l = math.hypot(dx, dy)
                    check(l > 0, "Duplicate vertex")
                    length += l
                    if min(abs(dx), abs(dy), abs(abs(dx)-abs(dy))) > .0001:
                        off += 1
                    vectors[(face, a)].append((dx/l, dy/l))
                    vectors[(face, b)].append((-dx/l, -dy/l))
            else:
                check(c["kind"] in ("pad", "polygon"), "Unflattened track")
        check(length > 0, "No explicit routes on "+net)
        corners = [a*c+b*d for rays in vectors.values() if len(rays) == 2 for (a, b), (c, d) in [rays]]
        score = dict(lengthMm=length, vias=count, bends=sum(t > -.999999 for t in corners),
                     acute=sum(t > 1e-6 for t in corners), non45=off)
        results[net] = score
        for metric, limit in limits.items():
            if score[metric] > num(limit)+1e-8:
                findings.append(dict(net=net, metric=metric, limit=limit, actual=score[metric]))
    return dict(status="FAIL" if findings else "HOLD" if hold else "PASS", errors=findings, review=hold,
                metrics=results, scope="Explicit tracks, exact degree-two vertices and declared via centers. "
                "Native counts supplied by caller. No electrical acceptance, connectivity or pour inference.")


if __name__ == "__main__":
    raise SystemExit(run(__doc__, ("board", "job"), solve))
