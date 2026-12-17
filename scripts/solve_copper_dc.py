"""Finite-volume DC estimate on declared effective copper, with separate plated via segments."""
from build_ground_plane import shape, polygon
from check_copper_connectivity import geometry_dependency
from pcb_study import check, key, num, run
from plan_board_routes import FOUR, GEOMETRY


def cg(np, n, u, v, g, rhs):
    """Jacobi preconditioning. Ground node zero represents the ideal source."""
    def scatter(a):
        return np.bincount(u, a, minlength=n)-np.bincount(v, a, minlength=n)

    diag = np.bincount(u, g, minlength=n)+np.bincount(v, g, minlength=n)
    diag[diag == 0] = 1
    x, r = np.zeros(n), rhs.copy()
    p = r/diag
    rz = (r*p).sum()
    for k in range(1, 6001):
        ap = scatter(g*(p[u]-p[v]))
        ap[0] = 0
        denom = (p*ap).sum()
        check(denom > 0, "Singular DC system")
        alpha = rz/denom
        x += alpha*p
        r -= alpha*ap
        if abs(r).max() <= rhs.sum()*1e-9:
            return x, k, scatter(g*(x[u]-x[v]))
        z = r/diag
        new = (z*r).sum()
        p = z+(new/rz)*p
        rz = new
    raise ValueError("No convergence at 6000 iterations, refine or restrict the domain")


def solve(board, job):
    geometry_dependency()
    import numpy as np
    import shapely as sh
    check(job["schema"] == "easyeda-copper-dc/v1" and board["unit"] == "mm", "Schema/unit")
    stack = board["copperLayers"]
    check((board["schema"], stack) in [(GEOMETRY, [1, 2]), (FOUR, [1, 15, 16, 2])], "Physical stack required")
    net, step, rho = key(job["net"]), num(job["stepMm"], positive=True), num(job["rhoOhmM"], positive=True)
    check(net not in ("N/C", "NC") and key(job["basis"]), "Name rail and measurement or assumption basis")
    ts = {int(l): num(t, positive=True)*1e-6 for l, t in job["copperUm"].items()}
    check(set(job["copperUm"]) == set(map(str, stack)), "Specify thickness for every layer")
    copper = {key(c["id"]): c for c in board["copper"]}
    check(len(copper) == len(board["copper"]), "Duplicate copper ID")
    area = polygon(board["board"])
    selected = {i: c for i, c in copper.items() if c["net"] == net}
    check(selected and all(c["layers"] and set(c["layers"]) <= set(stack) for c in selected.values()),
          "Missing or unknown layer")
    planes = board.get("innerPlanes", [])
    check([p["layer"] for p in planes] == stack[1:-1], "Provide effective inner layers")
    drills = [h for h in board["holes"] if h["plated"] and h.get("net") == net]
    voids = sh.union_all([shape(h) for h in board["holes"]])
    metal = {}
    for layer in stack:
        parts = [shape(c) for c in selected.values() if layer in c["layers"]]
        parts += [shape(c) for p in planes if p["layer"] == layer and p["net"] == net for c in p["polygons"]]
        metal[layer] = sh.union_all(parts).intersection(area).difference(voids)
        sh.prepare(metal[layer])
    check(len({d["id"] for d in drills}) == len(drills) and
          {d["id"] for d in drills} == set(job["viaSegments"]), "Declare every plated path on this net")
    cells, samples, edges, count, visits = {}, {}, [], 0, 0
    for layer, region in metal.items():
        if region.is_empty:
            continue
        xmin, ymin, xmax, ymax = region.bounds
        nx, ny = [int(round((end-start)/step)) for start, end in ((xmin, xmax), (ymin, ymax))]
        visits += nx*ny
        check(nx*ny and visits <= 2500000, "Empty or oversized mesh. Change pitch or use a smaller test case")
        x = xmin+step*(np.arange(nx)+.5)
        y = ymin+step*(np.arange(ny)+.5)
        sel = sh.contains_xy(region, x[None, :], y[:, None])
        iy, ix = np.nonzero(sel)
        check(0 < len(ix) and count+len(ix) <= 200000, "Grid misses material or exceeds 200k metal cells")
        grid = np.full(sel.shape, -1, dtype=int)
        grid[iy, ix] = np.arange(count, count+len(ix))
        samples[layer] = np.column_stack((x[ix], y[iy]))
        cells[layer] = grid[iy, ix]
        count += len(ix)
        # Cell centers alone can accidentally short narrow slots. Test every link.
        for a, b in ((grid[:, :-1], grid[:, 1:]), (grid[:-1], grid[1:])):
            keep = (a >= 0) & (b >= 0)
            u, v = a[keep], b[keep]
            xy = samples[layer]
            start = cells[layer][0]
            lines = sh.linestrings(np.stack((xy[u-start], xy[v-start]), axis=1))
            safe = sh.covers(region, lines)
            edges.append((layer, u[safe], v[safe], ts[layer]/rho))

    def contacts(layer, patch):
        check(layer in samples, "No copper on terminal layer")
        ids = cells[layer][sh.contains_xy(patch, *samples[layer].T)]
        check(len(ids), "Mesh misses contact. Refine pitch or check annulus")
        return ids

    def terminal(i):
        pad = selected[i]
        check(pad["kind"] == "pad" and len(pad["layers"]) == 1, "Use single-layer terminal patches")
        layer, patch = pad["layers"][0], shape(pad)
        check(metal[layer].covers(patch), "Incomplete terminal or hole inside contact patch")
        return contacts(layer, patch)

    parent = np.arange(count)
    busy = np.zeros(count, dtype=bool)

    def tie(ids):
        check(not busy[ids].any(), "Overlapping terminal/annulus. Explicit contact model required")
        busy[ids] = True
        parent[ids] = ids[0]
        return ids[0]

    src = tie(terminal(job["sourcePad"]))
    loads = {key(i): (tie(terminal(i)), num(a, positive=True)) for i, a in job["loadsA"].items()}
    check(loads, "No current specified")
    check({p["id"]+":drill" for p in selected.values() if p["kind"] == "circle"} ==
          {d["id"] for d in drills}, "Round lands and plated holes must correspond")
    barrels = []
    for d in drills:
        spec = job["viaSegments"][d["id"]]
        land = selected[spec["land"]]
        check(d["kind"] == land["kind"] == "circle" and land["id"]+":drill" == d["id"] and
              (d["x"], d["y"]) == (land["x"], land["y"]) and d["diameter"] < land["diameter"],
              "Only concentric, validated through-via lands supported")
        layers = spec["layers"]
        check([l for l in stack if l in layers] == layers and layers[0] == 1 and layers[-1] == 2 and
              len(layers) == len(spec["mOhm"])+1 and {1, 2} <= set(land["layers"]), "Ordered via contacts")
        disk = shape(land)
        for layer in stack:
            patch = metal[layer].intersection(disk)
            if layer in layers:
                check(patch.geom_type == "Polygon" and not patch.is_empty and
                      patch.area >= .98*(disk.area-shape(d).area), "Fragmented/missing via land")
            else:
                check(patch.is_empty or patch.area < 1e-10, "Undeclared layer contact at barrel")
        taps = [tie(contacts(l, disk)) for l in layers]
        for k, value in enumerate(spec["mOhm"]):
            barrels.append((d["id"], layers[k:k+2], taps[k], taps[k+1], 1000/num(value, positive=True)))
    parent[parent == src] = -1
    _, index = np.unique(parent, return_inverse=True)
    n = int(index.max())+1
    u, v, g = [np.concatenate([row[k] if k < 3 else np.full(len(row[1]), row[3]) for row in edges]+
                              [np.asarray([bar[k+1] for bar in barrels], dtype=float if k == 3 else int)])
               for k in (1, 2, 3)]
    a, b = index[u], index[v]
    # Leave isolated copper islands at zero injection. Reject every disconnected load.
    adjacent = [[] for _ in range(n)]
    for i, j in zip(a.tolist(), b.tolist()):
        adjacent[i].append(j)
        adjacent[j].append(i)
    seen, queue = {0}, [0]
    for i in queue:
        for j in adjacent[i]:
            if j not in seen:
                seen.add(j)
                queue.append(j)
    rhs = np.zeros(n)
    for label, (node, amp) in loads.items():
        if index[node] not in seen:
            return dict(status="BLOCKED", reason="Load disconnected on mesh", pad=label, stepMm=step)
        rhs[index[node]] += amp
    x, iterations, balance = cg(np, n, a, b, g, rhs)
    current = g*(x[b]-x[a])
    dissipation = current**2/g
    watts = float((rhs*x).sum())
    kcl = float(np.max(abs(balance[1:]-rhs[1:])))
    check(kcl <= 1e-7*rhs.sum() and abs(balance[0]+rhs.sum()) < 1e-6*rhs.sum() and
          abs(watts-dissipation.sum()) <= 1e-6*watts, "Power or current balance failed")
    peaks, cursor = [], 0
    for layer, fr, to, _ in edges:
        end = cursor+len(fr)
        if end > cursor:
            k = cursor+int(abs(current[cursor:end]).argmax())
            point = samples[layer][[u[k]-cells[layer][0], v[k]-cells[layer][0]]].mean(axis=0)
            peaks.append(dict(layer=layer, xyMm=point.tolist(), linkA=abs(float(current[k])),
                              axisAmm2=abs(float(current[k]))/(step*ts[layer]*1000)))
        cursor = end
    via = [dict(drill=d, layers=ls, amps=float(current[cursor+k]), lossW=float(dissipation[cursor+k]))
           for k, (d, ls, *_) in enumerate(barrels)]
    return dict(status="CANDIDATE", net=net, basis=job["basis"], stepMm=step, cells=count, iterations=iterations,
                isolatedNodes=n-len(seen), residualA=kcl, sourceA=float(-balance[0]), lossW=float(dissipation.sum()),
                dropMv={i: float(x[index[node]]*1000) for i, (node, _) in loads.items()}, viaCurrents=via,
                peakLinks=peaks, scope="One net, equipotential pads/annuli, 4-neighbor mesh. Peaks by axis. "
                "Compare a finer mesh. No return path, material verification, thermal or ampacity sign-off.")


if __name__ == "__main__":
    raise SystemExit(run(__doc__, ("board", "job"), solve))
