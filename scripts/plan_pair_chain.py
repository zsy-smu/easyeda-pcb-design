"""Route two ordered, branch-free rows of differential waypoints. No PCB writes."""
from pcb_study import check, key, num, run
from plan_pair_channel import solve as leg
from check_copper_connectivity import geometry_dependency


def solve(board, job):
    geometry_dependency()
    from shapely.geometry import LineString

    check(job["schema"] == "easyeda-pair-chain/v1", "Wrong pair-chain schema")
    a, b = job["paths"]
    check(3 <= len(a) == len(b) <= 12 and len(set(a+b)) == len(a+b), "Provide 3..12 distinct pad pairs")
    copper = {key(c["id"]): c for c in board["copper"]}
    nets = [key(copper[row[0]]["net"]) for row in (a, b)]
    check("__frozen__" not in nets, "Reserved net label")
    axis = job["axis"]
    check(axis in ("x", "y") and len(set(nets)) == 2, "Invalid axis or nets")
    for row, net in zip((a, b), nets):
        check({i for i, c in copper.items() if c["net"] == net} == set(row),
              "Branch, unknown pad, or existing route on "+net)
        xs = [copper[i][axis] for i in row]
        check(all((v-u)*(xs[-1]-xs[0]) > 0 for u, v in zip(xs, xs[1:])), "Nonmonotone waypoints")
    check(not set(nets).intersection(h.get("net") for h in board["holes"]), "No drilled pair terminals")
    stats, paths = [], [[], []]
    result = dict(status="BLOCKED", candidate=None, legs=stats,
                  scope="Ordered single-face projected centerlines. No forks, impedance, delay or native DRC.")
    for i in range(len(a)-1):
        ids = [a[i:i+2], b[i:i+2]]
        active = set(ids[0]+ids[1])
        local = [dict(c, net="__frozen__") if c["net"] in nets and c["id"] not in active else c
                 for c in board["copper"]]
        r = leg(dict(board, copper=local), dict(job, paths=ids, schema="easyeda-pair-channel/v1"))
        hit = r["candidate"]
        stats.append(dict(paths=ids, tested=r["tested"], rejected=r["blocked"], found=bool(hit)))
        if not hit:
            return dict(result, reason="blocked leg")
        stats[-1].update(straightOverlapMm=hit["straightOverlapMm"])
        for points, trace in zip(paths, hit["tracks"]):
            pts = trace["points"]
            if points:
                check(points[-1] == pts[0] or max(abs(x-y) for x, y in zip(points[-1], pts[0])) < 1e-8,
                      "Discontinuous leg")
                pts = pts[1:]
            points.extend(pts)
    u, v = map(LineString, paths)
    width = num(job["widthMm"], positive=True)
    gap, skew = u.distance(v)-width, abs(u.length-v.length)
    if not u.is_simple or not v.is_simple or gap+1e-8 < job["gapMm"] or skew > job["maxSkewMm"]+1e-9:
        return dict(result, reason="combined geometry or skew")
    return dict(result, status="CANDIDATE", referenceChecked=r["referenceChecked"],
                candidate=dict(lengthsMm=[u.length, v.length], skewMm=skew, minGapMm=gap,
                               tracks=[dict(net=n, layers=[job["layer"]], kind="track", width=width, points=p)
                                       for n, p in zip(nets, paths)]))


if __name__ == "__main__":
    raise SystemExit(run(__doc__, ("board", "job"), solve))
