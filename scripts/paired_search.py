"""Search from both terminals, meeting on either outer face.

The two fronts can each drill once. They share the caller's expansion quota,
obstacle checks and reference-plane checks. This heuristic finds a candidate,
not a lower bound or a proof of infeasibility.
"""
import heapq
import itertools
import math


STEPS = tuple(
    (dx, dy, math.hypot(dx, dy))
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1),
                   (1, 1), (1, -1), (-1, 1), (-1, -1))
)


def unwind(chain):
    while chain is not None:
        yield chain[0]
        chain = chain[1]


def search(starts, ends, start, goal, xy, nx, ny, grid, via_cost, budget,
           safe_segment, safe_via, pitch, guidance):
    """Each side keeps a single best predecessor chain per cell and face."""
    roots = sorted(starts), sorted(ends)
    heaps = [], []
    best = {}, {}
    closed = set(), set()
    count = itertools.count()
    terminals = start, goal

    def push(side, cell, cost, link, via):
        # Persist the actual path, including the drill the pitch test refers to.
        best[side][cell] = cost, link, via
        a, b = xy(cell)
        x, y = terminals[1 - side]
        dx, dy = abs(x - a), abs(y - b)
        h = max(dx, dy) + (math.sqrt(2) - 1) * min(dx, dy)
        rank = round(cost + guidance.weight * h, 9)
        heapq.heappush(heaps[side], (rank, round(h, 9), next(count), cost, cell))

    def join(cell, side, link, drill):
        other = best[1 - side].get(cell)
        if other is None:
            return None
        _, alt, via = other
        if drill is not None and via is not None and math.dist(drill, via) <= pitch + 1e-8:
            return None
        path = list(reversed(list(unwind(link)))) + list(unwind(alt))[1:]
        if side:
            path.reverse()
        # A first meeting can also contain an earlier common cell. Removing
        # the enclosed loop preserves both the exact point and its face.
        simple, indices = [], {}
        for vertex in path:
            if vertex in indices:
                while len(simple) > indices[vertex] + 1:
                    del indices[simple.pop()]
            else:
                indices[vertex] = len(simple)
                simple.append(vertex)
        return simple

    for side in (0, 1):
        for cell in roots[side]:
            push(side, cell, math.dist(terminals[side], xy(cell)), (cell, None), None)
    used, side = 0, 1
    while used < budget and (heaps[0] or heaps[1]):
        if heaps[1 - side]:
            side = 1 - side
        _, _, _, cost, cell = heapq.heappop(heaps[side])
        states = best[side]
        if cell in closed[side] or cost != states[cell][0]:
            continue
        used += 1
        closed[side].add(cell)
        _, link, drill = states[cell]
        found = join(cell, side, link, drill)
        if found:
            return found, used, None
        x, y, layer = cell
        pos = xy(cell)
        prev = link[1][0] if link[1] else None
        if drill is None:
            move = (x, y, 3 - layer)
            score = cost + via_cost
            if (move not in closed[side] and (move not in states or score + 1e-10 < states[move][0])
                    and safe_via(pos)):
                push(side, move, score, (move, link), pos)
        for dx, dy, dist in STEPS:
            move = (x + dx, y + dy, layer)
            if move in closed[side] or not (0 <= move[0] <= nx and 0 <= move[1] <= ny):
                continue
            dest = xy(move)
            score = cost + dist * grid + guidance.penalty(dest, layer, prev, cell, move, grid)
            if move in states and score + 1e-10 >= states[move][0]:
                continue
            if safe_segment(pos, dest, layer):
                push(side, move, score, (move, link), drill)
    return None, used, "budget_exhausted" if heaps[0] or heaps[1] else "fronts_not_joined"


def phase_offset(phase):
    """Fractions of one routing pitch. Never translate copper or board edges."""
    if not (isinstance(phase, list) and len(phase) == 2
            and all(type(x) in (int, float) and 0 <= x < 1 for x in phase)):
        raise ValueError("gridPhase needs two fractions in [0, 1)")
    return tuple(phase)


def local_window(board_bounds, start, goal, grid, cap):
    """Fit both terminals in a local integer-grid window without moving its phase."""
    left, bottom, right, top = board_bounds
    dims = [math.floor((right - left) / grid), math.floor((top - bottom) / grid)]
    if 2 * (dims[0] + 1) * (dims[1] + 1) <= cap:
        return None
    limits = []
    for i, origin in enumerate((left, bottom)):
        values = [(point[i] - origin) / grid for point in (start, goal)]
        limits.append((max(0, math.floor(min(values)) - 1), min(dims[i], math.ceil(max(values)) + 1)))
    def box(extra):
        return [(max(0, a - extra), min(d, b + extra)) for (a, b), d in zip(limits, dims)]
    def fits(extra):
        return 2 * math.prod(b - a + 1 for a,b in box(extra)) <= cap
    if not fits(0):
        raise ValueError("Both terminal exits cannot fit inside the grid budget")
    low, high = 0, max(dims)
    while high - low > 1:
        middle = (low + high) // 2
        if fits(middle):
            low = middle
        else:
            high = middle
    return box(low)
