"""Deterministic multi-component placement search with real route feedback."""

from collections import defaultdict, Counter
from functools import lru_cache
from itertools import combinations
import math
import random
import sys

from check_copper_connectivity import number, geometry_dependency
from build_ground_plane import polygon, shape
from plan_board_routes import execute, inventory, solve as route_board, replay, require, bound
from check_project_handoff import InputError
from plan_local_route import core
from placement_sites import assign, nearby_fixed, screen, guard_failures, subdivide_empty

INPUT = "easyeda-board-placement-input/v1"


def xy(p):
    a, b = p
    return number(a), number(b)


def rect(vals):
    from shapely.geometry import box

    x, y, u, v = map(number, vals)
    require(x < u and y < v, "Empty rectangle")
    return box(x, y, u, v)


def move(pt, origin, pose):
    x, y = pt[0] - origin[0], pt[1] - origin[1]
    a, b = ((x, y), (-y, x), (-x, -y), (y, -x))[pose[2] // 90]
    return a + pose[0], b + pose[1]


class NoSeed(InputError):
    """The permitted baseline seed sampler did not find a valid assignment."""


def solve(board, req):
    """Optional second placement pool with a non-regression guard on routed results."""
    if "preserveBaseline" not in req:
        return run_pool(board, req)
    require(type(req["preserveBaseline"]) is bool, "Invalid baseline choice")
    normal = {k: v for k, v in req.items() if k != "preserveBaseline"}
    if not req["preserveBaseline"]:
        return run_pool(board, normal)
    require("siteBudget" in req, "Specify a site budget for guarded refinement")
    bound(req["siteBudget"], 1, 50000)
    try:
        baseline = run_pool(board, {k: v for k, v in normal.items() if k not in ("siteBudget", "refineEmptySites")})
    except NoSeed:
        baseline = None
    incumbent = baseline if baseline and baseline["status"] == "CANDIDATE" else None
    improved = run_pool(board, normal, incumbent)
    use_new = not incumbent or improved["status"] == "CANDIDATE"
    result = improved if use_new else baseline
    summary = dict(
        selectedPool="screened" if use_new else "original",
        originalStatus=baseline["status"] if baseline else "no_seed",
        originalTrials=len(baseline["trials"]) if baseline else 0,
        screenedTrials=len(improved["trials"]),
        screenedReason=improved.get("reason"),
        siteReview=improved["siteReview"],
        rejectedByGuard=sum(bool(q.get("guardRejected")) for q in improved["trials"]),
        rejectionReasons=dict(Counter(reason for q in improved["trials"]
                                      for reason in q.get("guardReasons", []))),
        totalExpansions=sum(q["expansions"] for pool in (baseline, improved)
                            if pool for q in pool["trials"]),
    )
    if incumbent:
        summary["originalMetrics"] = baseline["plan"]["metrics"]
    return dict(result, refinement=summary)


def run_pool(board, req, incumbent=None):
    geometry_dependency()
    from shapely.affinity import rotate, translate

    fields = set(
        "schema routing components movable deferredNets bodyGapMm keepouts limits seed iterations shortlist cellMm congestionWeight".split()
    )
    require(
        fields <= req.keys() <= fields | {"functionalGroups", "portAccess", "siteBudget", "refineEmptySites"}
        and req["schema"] == INPUT,
        "Expected explicit placement fields",
    )
    base = req["routing"]
    deferred = req["deferredNets"]
    require(
        isinstance(deferred, list)
        and all(isinstance(n, str) and n.strip() for n in deferred)
        and not set(deferred).intersection(set(base["widths"]) | set(base["protectedNets"])),
        "Separate movable deferred nets from protected nets",
    )
    route = dict(base, protectedNets=base["protectedNets"] + deferred)
    _, _, rules, _ = inventory(board, route)
    require(board["copperLayers"] == [1, 2], "Placement supports pre-route two-layer boards only")
    require(all(p["kind"] == "pad" for p in board["copper"]), "Do not move parts with routed copper")
    gap = number(req["bodyGapMm"])
    weight = number(req["congestionWeight"])
    cell = number(req["cellMm"], True)
    require(min(gap, weight) >= 0 and cell >= rules["grid"], "Invalid spacing or cell")
    rng = random.Random(bound(req["seed"], 0, 2**32 - 1))
    iterations = bound(req["iterations"], 1, 50000)
    count = bound(req["shortlist"], 1, 12)
    region = polygon(board["board"])
    require(
        max(region.bounds[2] - region.bounds[0], region.bounds[3] - region.bounds[1]) / cell <= 1000,
        "Excessive congestion grid",
    )
    keep = [rect(b) for b in req["keepouts"]]
    hole_shapes = [shape(h) for h in board["holes"]]
    components = req["components"]
    mobile = req["movable"]
    ids = sorted(mobile)
    require(
        1 <= len(ids) <= 32 and set(ids) <= components.keys(), "Select 1 to 32 authorized movable IDs"
    )
    site_budget = bound(req["siteBudget"], len(ids), 50000) if "siteBudget" in req else 0
    refine = req.get("refineEmptySites", {})
    if "refineEmptySites" in req:
        require(site_budget and isinstance(refine, dict) and refine and set(refine) <= set(ids),
                "Name authorized movable components and a site budget for finer sampling")
    grids = {}
    groups = defaultdict(list)
    pins = {}
    for p in board["copper"]:
        groups[p["componentId"]].append(p)
        pins[p["id"]] = p
    require(set(components) == set(groups), "Complete pad-owner and body inventory required")
    if "componentCount" in board:
        require(board["componentCount"] == len(components), "Component count mismatch")
    bodies = {}
    anchors = {}
    for k, c in components.items():
        require(
            set(c) == {"origin", "body", "locked", "layers"} and type(c["locked"]) is bool,
            "Explicit body, origin, layers and lock required",
        )
        require(
            c["layers"] and set(c["layers"]) <= {1, 2} and all(type(l) is int for l in c["layers"]),
            "Invalid body side",
        )
        anchors[k] = xy(c["origin"])
        bodies[k] = rect(c["body"])
        if board.get("placements"):
            native = board["placements"][k]
            require(
                math.dist(xy(native["origin"]), anchors[k]) <= 1e-6 and native["layer"] in c["layers"],
                "Body origin or side differs from native placement",
            )
    fixed = set(groups) - set(ids)
    ports = req.get("portAccess", [])
    functions = req.get("functionalGroups", [])
    require(
        isinstance(ports, list)
        and len(ports) <= 64
        and isinstance(functions, list)
        and len(functions) <= 128,
        "Invalid functional constraints",
    )
    for port in ports:
        require(
            set(port) == {"componentId", "side", "marginMm"} and port["componentId"] in fixed,
            "Fixed connector required",
        )
        owner = port["componentId"]
        margin = number(port["marginMm"])
        require(
            components[owner]["locked"]
            and margin >= 0
            and port["side"] in ("left", "right", "top", "bottom"),
            "Lock connector and specify exit side",
        )
        a, b, c, d = bodies[owner].bounds
        l, f, r, t = region.bounds
        corridor = rect(
            dict(
                left=(min(l, a) - 1, b - margin, a, d + margin),
                right=(c, b - margin, max(c, r) + 1, d + margin),
                top=(a - margin, d, c + margin, max(d, t) + 1),
                bottom=(a - margin, min(f, b) - 1, c + margin, b),
            )[port["side"]]
        )
        for other in fixed - {owner}:
            require(
                bodies[other].distance(corridor) > gap
                and all(
                    shape(p).distance(corridor) > gap + p.get("geometryTolerance", 0)
                    for p in groups[other]
                ),
                "Connector access obstructed: " + other,
            )
        keep.append(corridor)
    gaps = rules["clearanceByNet"]
    baseline = []
    sites = {}
    for k in ids:
        params = mobile[k]
        require(
            set(params) == {"bounds", "pitch", "angles"}
            and params["angles"]
            and all(type(a) is int and a in (0, 90, 180, 270) for a in params["angles"])
            and 0 in params["angles"],
            "Authorized rectangle and quarter turns required",
        )
        require(
            not components[k]["locked"]
            and len(components[k]["layers"]) == 1
            and not any(
                p.get("locked")
                or p["layers"] != components[k]["layers"]
                or p["net"] in base["protectedNets"]
                or p.get("hole")
                or any(h["id"] == p["id"] + ":drill" for h in board["holes"])
                for p in groups[k]
            ),
            "Movable components must be unlocked single-side SMDs outside protected nets",
        )
        if "placements" in board:
            require(
                board["placements"][k].get("locked") is False, "Native component lock unknown or set"
            )
        require(not any(h.get("componentId") == k for h in board["holes"]), "Fixed component drill")
        x0, y0, x1, y1 = rect(params["bounds"]).bounds
        pitch = number(params["pitch"], True)
        nx, ny = int((x1 - x0) / pitch + 1e-8) + 1, int((y1 - y0) / pitch + 1e-8) + 1
        require(nx * ny * len(params["angles"]) <= 25000, "Too many sites per part")
        if k in refine:
            divisor = bound(refine[k], 2, 4)
            step = pitch / divisor
            require(step > 0, "Invalid refined pitch")
            sx = math.floor((x1 - x0) / step) + 1
            sy = math.floor((y1 - y0) / step) + 1
            require(sx * sy * len(params["angles"]) <= 25000, "Too many refined sites per part")
            grids[k] = (x0, y0, step, sx, sy, params["angles"], divisor)
        orig = (*anchors[k], 0)
        require(x0 <= orig[0] <= x1 and y0 <= orig[1] <= y1, "Starting point outside allowed sites")
        baseline.append(orig)
        sites[k] = tuple(
            sorted(
                {
                    (x0 + i * pitch, y0 + j * pitch, a)
                    for i in range(nx)
                    for j in range(ny)
                    for a in params["angles"]
                }
                | {orig}
            )
        )
    start = tuple(baseline)
    limits = []
    proximity = []
    for group in functions:
        require(
            set(group) == {"role", "anchor", "members", "maxMm", "weight"}
            and group["role"] in ("decoupling", "feedback", "filter", "bus", "local"),
            "Explicit functional role and pad group required",
        )
        a = group["anchor"]
        members = group["members"]
        require(
            a in pins
            and isinstance(members, list)
            and 1 <= len(members) <= 32
            and len(set(members)) == len(members)
            and a not in members
            and set(members) <= pins.keys(),
            "Unknown or duplicate functional pin",
        )
        for b in members:
            maximum = number(group["maxMm"], True)
            factor = number(group["weight"], True)
            require(
                factor <= 100 and pins[a]["componentId"] != pins[b]["componentId"],
                "Use separate components and bounded weight",
            )
            limits.append((a, b, maximum))
            proximity.append((a, b, factor))
    for entry in req["limits"]:
        require(
            set(entry) == {"a", "b", "maxMm"}
            and entry["a"] in pins
            and entry["b"] in pins
            and entry["a"] != entry["b"],
            "Bind each distance limit to actual pad IDs",
        )
        limits.append((entry["a"], entry["b"], number(entry["maxMm"], True)))
    safe_area = region.buffer(-rules["edgeClearance"])
    obstacles = [(shape(o), o["clearance"]) for o in rules["keepouts"]]
    # Prune impossible mobile sites against pinned anchors, including rotated pads.
    raw_counts = {k: len(sites[k]) for k in ids}
    pin_reach = defaultdict(list)

    def reachable(k, pose):
        return all(math.dist(move(src, anchors[k], pose), dst) <= cap + 1e-8
                   for src, dst, cap in pin_reach[k])

    for a, b, maximum in limits if proximity or site_budget else []:
        for u, v in ((pins[a], pins[b]), (pins[b], pins[a])):
            owner = u["componentId"]
            if owner in mobile and v["componentId"] in fixed:
                pin_reach[owner].append(((u["x"], u["y"]), (v["x"], v["y"]), maximum))
    for owner in pin_reach:
        sites[owner] = tuple(t for t in sites[owner] if reachable(owner, t))
        if not site_budget:
            require(sites[owner], "No permitted site within pin reach")

    @lru_cache(maxsize=8192)
    def pose(k, t):
        ox, oy = anchors[k]
        x, y, a = t
        body = translate(rotate(bodies[k], a, origin=(ox, oy)), x - ox, y - oy)
        pads = []
        for o in groups[k]:
            u, v = move((o["x"], o["y"]), anchors[k], t)
            p = dict(o, x=u, y=v, rotation=(o.get("rotation", 0) + a) % 360)
            pads.append((p, *core(p)))
        return body, pads

    @lru_cache(maxsize=60000)
    def separated(k, t, j, q):
        b, ps = pose(k, t)
        other, qs = pose(j, q)
        left, right = components[k]["layers"], components[j]["layers"]
        if set(left) & set(right) and b.distance(other) <= gap + 1e-8:
            return False
        for pads, body, layers in [(ps, other, right), (qs, b, left)]:
            for p, c, r in pads:
                if (
                    set(p["layers"]) & set(layers)
                    and c.distance(body) <= gap + r + p.get("geometryTolerance", 0) + 1e-8
                ):
                    return False
        for p, c, r in ps:
            for f, d, s in qs:
                if not set(p["layers"]) & set(f["layers"]):
                    continue
                netgap = (
                    0
                    if p["net"] is not None and p["net"] == f["net"]
                    else max(gaps[p["net"] or "NC"], gaps[f["net"] or "NC"])
                )
                if (
                    c.distance(d)
                    <= netgap
                    + r
                    + s
                    + p.get("geometryTolerance", 0)
                    + f.get("geometryTolerance", 0)
                    + 1e-8
                ):
                    return False
        return True

    nearby = (nearby_fixed(fixed, anchors, pose, max([gap, *gaps.values()])) if site_budget
              else lambda body, pads: sorted(fixed))

    @lru_cache(maxsize=8192)
    def rejection(k, t):
        body, ps = pose(k, t)
        if not safe_area.covers(body):
            return "body_edge"
        if any(body.distance(g) <= gap for g in keep + hole_shapes):
            return "body_keepout_or_hole"
        for p, c, r in ps:
            r += p.get("geometryTolerance", 0)
            if not safe_area.covers(c) or safe_area.boundary.distance(c) <= r:
                return "pad_edge"
            if any(c.distance(g) <= r + gap for g in keep):
                return "pad_keepout"
            if any(c.distance(g) <= r + s + 1e-8 for g, s in obstacles):
                return "copper_keepout"
            if any(
                c.distance(g) <= r + max(rules["npthClearance"], rules["viaDrillToSmdClearance"])
                for g in hole_shapes
            ):
                return "drill_spacing"
        for j in nearby(body, ps):
            if not separated(k, t, j, (*anchors[j], 0)):
                return "fixed:" + j
        return None

    def evaluate(state):
        if any(rejection(k, t) is not None for k, t in zip(ids, state)):
            return None
        if any(
            not separated(ids[a], state[a], ids[b], state[b])
            for a, b in combinations(range(len(ids)), 2)
        ):
            return None
        moved = {p["id"]: p for k, t in zip(ids, state) for p, _, _ in pose(k, t)[1]}
        loc = {i: (p["x"], p["y"]) for i, p in (pins | moved).items()}
        if any(math.dist(loc[a], loc[b]) > limit + 1e-8 for a, b, limit in limits):
            return None
        # Estimate hot cells by the demand of a star from each net's median.
        pressure = Counter()
        hpwl = 0.0
        for net, pids in nets.items():
            xs, ys = zip(*(loc[p] for p in pids))
            hpwl += max(xs) - min(xs) + max(ys) - min(ys)
            mid = len(xs) // 2
            u, v = sorted(xs)[mid], sorted(ys)[mid]
            touched = set()
            for x, y in zip(xs, ys):
                size = max(1, math.ceil(2 * math.hypot(x - u, y - v) / cell))
                for f in range(size + 1):
                    touched.add(
                        (
                            math.floor((x + (u - x) * f / size) / cell),
                            math.floor((y + (v - y) * f / size) / cell),
                        )
                    )
            pressure.update(touched)
        conflicts = sum(v * (v - 1) // 2 for v in pressure.values())
        local = sum(factor * math.dist(loc[a], loc[b]) for a, b, factor in proximity)
        return (hpwl + cell * weight * conflicts + local, hpwl, conflicts, local)

    nets = defaultdict(list)
    for p in pins.values():
        if p["net"] in base["widths"]:
            nets[p["net"]].append(p["id"])
    screened = {}
    if site_budget:
        sites, screened = screen(ids, sites, anchors, site_budget, rejection)
        for k in ids:
            s = screened["parts"][k]
            s["excludedByPinLimit"] = raw_counts[k] - s["allowed"]
        if grids:
            subdivide_empty(sites, screened, grids, anchors, reachable, rejection)
        screened["assignments"] = 0

    def no_seed(reason):
        return dict(
            schema="easyeda-board-placement-report/v1", sourceRevision=board["sourceRevision"],
            pcbUuid=board["pcbUuid"], planningOnly=True, seed=req["seed"], status="INCOMPLETE",
            reason=reason, siteReview=screened, feasiblePoses=0, acceptedSteps=0, illegalSteps=0,
            baseline=None, seedRepacked=False, selected=None, trials=[], movedPads=[], plan=None,
            deferredNets=deferred, scope="No candidate. Applies only to these bounds, models and checks.",
        )

    if site_budget and any(not sites[k] for k in ids):
        complete = any(not sites[k] and screened["parts"][k]["complete"] for k in ids)
        return no_seed("no_legal_site_in_domain" if complete else "site_budget_exhausted")
    current = evaluate(start)
    state = start
    seeded = current is None
    if seeded and site_budget:
        def locate(pin_id, chosen):
            pad = pins[pin_id]
            k = pad["componentId"]
            p = (pad["x"], pad["y"])
            return move(p, anchors[k], chosen[k]) if k in chosen else p

        def rank(k, t):
            chosen = {k: t}
            return sum(weight * math.dist(locate(a, chosen), locate(b, chosen))
                       for a, b, weight in proximity
                       if k in (pins[a]["componentId"], pins[b]["componentId"]))

        def compatible(k, t, picked):
            if any(not separated(k, t, j, q) for j, q in picked.items()):
                return False
            chosen = dict(picked)
            chosen[k] = t
            return all(math.dist(locate(a, chosen), locate(b, chosen)) <= limit + 1e-8
                       for a, b, limit in limits
                       if all(pins[pin]["componentId"] in fixed or pins[pin]["componentId"] in chosen
                              for pin in (a,b)))

        state, spent = assign(ids, sites, rank, compatible, site_budget)
        screened["assignments"] = spent
        if state is None:
            return no_seed("assignment_budget_exhausted" if spent >= site_budget
                           else "no_compatible_screened_seed")
        current = evaluate(state)
        require(current is not None, "Screened seed failed exact review")
    elif seeded:
        # Restore a legal seed for overlapping input footprints before annealing.
        for _ in range(10):
            chosen = {}
            for k in sorted(ids, key=lambda name: -bodies[name].area):
                choices = rng.sample(sites[k], min(len(sites[k]), 256))
                for trial in choices:
                    if rejection(k, trial) is None and all(separated(k, trial, j, q) for j, q in chosen.items()):
                        chosen[k] = trial
                        break
                else:
                    break
            if len(chosen) == len(ids):
                state = tuple(chosen[k] for k in ids)
                current = evaluate(state)
                if current is not None:
                    break
        if current is None:
            raise NoSeed("No legal seed found within the placement budget")
    initial = state
    good = {state: current}
    rejects = accepted = 0
    for step in range(iterations):
        idx = rng.randrange(len(ids))
        k = ids[idx]
        candidate = list(state)
        if len(ids) > 1 and rng.random() < 0.14:
            j = (idx + rng.randrange(1, len(ids))) % len(ids)
            candidate[idx] = (*state[j][:2], state[idx][2])
            candidate[j] = (*state[idx][:2], state[j][2])
            if candidate[idx] not in sites[k] or candidate[j] not in sites[ids[j]]:
                continue
        else:
            candidate[idx] = rng.choice(sites[k])
        proposal = tuple(candidate)
        if proposal == state:
            continue
        value = good.get(proposal) or evaluate(proposal)
        if value is None:
            rejects += 1
            continue
        good[proposal] = value
        # Fixed schedule in board units, independent of wall clock and dict order.
        temp = cell * 2 * (0.01 ** (step / iterations))
        if value[0] <= current[0] or rng.random() < math.exp((current[0] - value[0]) / temp):
            accepted += 1
            state, current = proposal, value
    trials = []
    best = None
    if incumbent:
        reference = incumbent["plan"]["metrics"]
        reference_pads = {p["id"]: p for p in incumbent["movedPads"]}
        reference_local = incumbent["trials"][incumbent["selected"]].get("weightedPinDistance", 0)

    def protected_distances(changes):
        points = pins | changes
        def position(i):
            return points[i]["x"], points[i]["y"]
        return [math.dist(position(g["anchor"]), position(m))
                for g in functions if g["role"] in ("feedback", "decoupling", "filter")
                for m in g["members"]]

    ordered = sorted((s for s in good if s != initial), key=lambda s: (good[s], s))
    sequence = [initial] + ordered[: min(2, count - 1)]
    # Reserve remaining trials for different escape geometries instead of
    # near-duplicates at the top of the wirelength ranking.
    pool = [s for s in ordered[:160] if s not in sequence]

    def novelty(s):
        distance = min(
            sum(
                min(2 * cell, math.dist(a[:2], b[:2])) + cell * 0.5 * (a[2] != b[2])
                for a, b in zip(s, q)
            )
            for q in sequence
        )
        return distance - (good[s][0] - good[ordered[0]][0])

    while pool and len(sequence) < count:
        pick = max(pool, key=novelty)
        sequence.append(pick)
        pool.remove(pick)
    for i, state in enumerate(sequence):
        changed = {p["id"]: p for k, t in zip(ids, state) for p, _, _ in pose(k, t)[1]}
        snapshot = dict(board, copper=[changed.get(p["id"], p) for p in board["copper"]])
        r = route_board(snapshot, route)
        score, hpwl, crowd, local = good[state]
        move_set = [
            dict(componentId=k, oldOrigin=list(anchors[k]), newOrigin=list(t[:2]), deltaDegrees=t[2])
            for k, t in zip(ids, state)
            if t != (*anchors[k], 0)
        ]
        trials.append(
            dict(
                index=i,
                changes=move_set,
                proxy=score,
                hpwlMm=hpwl,
                sharedCells=crowd,
                **({"weightedPinDistance": local} if proximity else {}),
                status=r["status"],
                unresolved=r["unresolved"],
                expansions=r["expansions"],
                metrics=r["metrics"],
            )
        )
        if r["status"] != "CANDIDATE":
            continue
        m = r["metrics"]
        if incumbent:
            # Extra route trials cannot buy shorter wires by worsening the
            # declared local objective, budgets or sensitive placement loops.
            reasons = guard_failures(reference, m, reference_local, local,
                                     protected_distances(reference_pads), protected_distances(changed))
            if reasons:
                trials[-1]["guardRejected"] = True
                trials[-1]["guardReasons"] = reasons
                continue
        # Compare actual routed cost, then bends, residual margin and edit count.
        key = (
            m["nominalCost"] + local,
            m["bends"],
            -(m["tightest"] or {"extraMm": 0})["extraMm"],
            len(move_set),
            i,
        )
        if best is None or key < best[0]:
            best = key, i, changed, r
    selected = best[1] if best else None
    if best and site_budget:
        # Independently check every fixed neighbour, not just spatial hits.
        for k, t in zip(ids, sequence[selected]):
            require(all(separated(k, t, j, (*anchors[j], 0)) for j in sorted(fixed)),
                    "Selected pose failed exhaustive fixed-component check")
        final = dict(board, copper=[best[2].get(p["id"], p) for p in board["copper"]])
        require(replay(final, route, best[3]["connections"]) == best[3]["metrics"],
                "Selected placement route replay mismatch")
    return dict(
        schema="easyeda-board-placement-report/v1",
        sourceRevision=board["sourceRevision"],
        pcbUuid=board["pcbUuid"],
        planningOnly=True,
        seed=req["seed"],
        status="CANDIDATE" if best else "INCOMPLETE",
        feasiblePoses=len(good),
        acceptedSteps=accepted,
        illegalSteps=rejects,
        baseline=None if seeded else 0,
        seedRepacked=seeded,
        selected=selected,
        trials=trials,
        movedPads=[p for key, p in best[2].items() if p != pins[key]] if best else [],
        plan=best[3] if best else None,
        **({"siteReview": screened} if site_budget else {}),
        deferredNets=deferred,
        **({"functionalGroups": functions, "portAccess": ports} if functions or ports else {}),
        scope="Offline composite candidate. Placement and dependent routes are inseparable. Fixed constraints and body envelopes are supplied, service space must be modeled. Deferred nets not routed.",
    )


if __name__ == "__main__":
    sys.exit(execute(solve, __doc__))
