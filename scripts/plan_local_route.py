#!/usr/bin/env python3
"""Bounded fixed-width two-layer A* candidate for ONE specified connection.

No electrical guesses, width fallback, live edits or claim of board completion.
Use a complete normalized ground-input geometry plus the route contract below.
"""
from __future__ import annotations

import argparse
import hashlib
import heapq
import itertools
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_ground_plane import shape, polygon
from check_copper_connectivity import geometry_dependency, number, Unsupported

SCHEMA = 'easyeda-local-route-candidate/v1'


def simple_paths(a, b):
    from simplify_local_route import shortcuts
    yield from shortcuts(a, b, 'shorten-ordinary')


def regularize(points, safe, limit=32):
    """Bounded visibility search only on a newly planned, single-face chain."""
    from shapely.geometry import LineString
    # State is the last heading at each retained waypoint. Edges go forward
    # in path order and consist of a straight or one validated 45-degree bend.
    original = points
    if len(points) > limit:
        # Repeated grid stair steps can dwarf the useful corners. Keep the
        # endpoints and the strongest deviations from each retained chord.
        def split(i, j):
            a, b = points[i], points[j]
            dx, dy = b[0]-a[0], b[1]-a[1]
            divisor = math.hypot(dx, dy) or 1
            return max(((abs((p[0]-a[0])*dy - (p[1]-a[1])*dx)/divisor,
                         -abs(2*k-i-j), k) for k, p in enumerate(points[i+1:j], i+1)),
                       default=(-1, 0, -1))
        indices = [0, len(points)-1]
        choices = {(0, indices[-1]): split(0, indices[-1])}
        while len(indices) < limit:
            i, j = max(choices, key=choices.get)
            _, _, k = choices.pop((i, j))
            indices.append(k)
            choices[i, k] = split(i, k)
            choices[k, j] = split(k, j)
        points = [original[k] for k in sorted(indices)]
    states = [{} for _ in points]
    states[0][None] = (0.0, [points[0]])
    eps = 1e-8

    def heading(a, b):
        return tuple(0 if abs(y-x) <= eps else (1 if y > x else -1) for x, y in zip(a, b))

    def score(path):
        return round(path[0], 8), len(path[1])

    for i, a in enumerate(points[:-1]):
        if not states[i]:
            continue
        for j in range(i+1, len(points)):
            b = points[j]
            for edge in simple_paths(a, b):
                segments = list(zip(edge, edge[1:]))
                first, last = heading(*segments[0]), heading(*segments[-1])
                if (0, 0) in (first, last) or not all(safe(u, v) for u, v in segments):
                    continue
                distance = sum(math.dist(u, v) for u, v in segments)
                for previous, (length, path) in states[i].items():
                    if previous and sum(x*y for x, y in zip(previous, first)) <= 0:
                        continue  # no 90-degree or sharper turns
                    merged = compact(path + [list(p) for p in edge[1:]])
                    candidate = length + distance, merged
                    if last not in states[j] or score(candidate) < score(states[j][last]):
                        states[j][last] = candidate
    if not states[-1]:
        return original
    length, chosen = min(states[-1].values(), key=score)
    # No more than the H/V/45 distance of the original graph steps.
    budget = 0.0
    extra = 0
    for a, b in zip(original, original[1:]):
        dx, dy = sorted(abs(x-y) for x, y in zip(a, b))
        budget += dy + (math.sqrt(2)-1)*dx
        extra += min(dx, dy-dx) > eps
    if length > budget + eps or len(chosen) > len(original) + extra or not LineString(chosen).is_simple:
        return original
    return chosen


def compact(points):
    """Remove redundant grid vertices only along the same directed line."""
    out = []
    for c in points:
        if len(out) >= 2:
            a, b = out[-2:]
            u, v = (b[0]-a[0], b[1]-a[1]), (c[0]-b[0], c[1]-b[1])
            if (u[0]*v[0] + u[1]*v[1] > 0 and
                    abs(u[0]*v[1] - u[1]*v[0]) <= 1e-10 * math.dist(a, c)):
                out.pop()
        out.append(c)
    return out


def core(obj):
    """A point, centerline or polygon plus an exact radial offset in mm."""
    from shapely.geometry import Point, LineString
    from shapely.affinity import rotate
    validated = shape(obj)
    kind = obj['kind']
    if kind == 'circle':
        return Point(obj['x'], obj['y']), obj['diameter'] / 2
    if kind in ('track', 'slot'):
        return LineString(obj['points']), obj['diameter' if kind == 'slot' else 'width'] / 2
    if kind == 'pad' and obj['shape'] in ('circle', 'oval'):
        x, y = obj['x'], obj['y']
        w, h = obj['width'], obj['height']
        if obj['shape'] == 'circle' or w == h:
            return Point(x, y), max(w, h) / 2
        dx, dy = max(0, w-h)/2, max(0, h-w)/2
        axis = LineString([(x-dx, y-dy), (x+dx, y+dy)])
        return rotate(axis, obj.get('rotation', 0), origin=(x, y)), min(w,h)/2
    return validated, 0.0


def distance_index(items):
    """Use obstacle-specific boxes for collision queries. Ranking uses all cores."""
    import numpy as np
    import shapely
    from shapely.strtree import STRtree
    if not items:
        return lambda center, radius, rank=False: math.inf
    shapes, offsets = map(np.asarray, zip(*items))
    coords = shapely.bounds(shapes)
    if (not np.isfinite(coords).all() or not np.isfinite(offsets).all()
            or np.any(offsets < 0)):
        raise Unsupported('Invalid obstacle geometry or clearance offset')
    # One large mounting pad should not expand every query on the board.
    # Each candidate still uses the exact core distance and original radius.
    boxes = shapely.box(coords[:, 0] - offsets, coords[:, 1] - offsets,
                        coords[:, 2] + offsets, coords[:, 3] + offsets)
    tree = STRtree(boxes)

    def margin(center, radius, rank=False):
        if rank:
            return float(np.min(shapely.distance(center, shapes) - offsets - radius - 1e-8))
        reach = radius + 2e-8
        x1, y1, x2, y2 = center.bounds
        indices = tree.query(shapely.box(x1-reach, y1-reach, x2+reach, y2+reach))
        if not len(indices):
            return math.inf
        if len(indices) <= 2:
            return min(center.distance(shapes[i]) - float(offsets[i]) - radius - 1e-8 for i in indices)
        return float(np.min(shapely.distance(center, shapes[indices]) - offsets[indices] - radius - 1e-8))
    return margin


def exit_estimate(n, exits, grid, via_cost):
    """Optimistic cost to a legal terminal exit, including its exact final stub."""
    x, y, layer = n[:3]
    best = math.inf
    for i, j, face, tail in exits:
        a, b = abs(i-x), abs(j-y)
        diag = min(a, b)
        cost = (max(a, b) + (math.sqrt(2)-1)*diag)*grid + tail
        if face != layer:
            cost += via_cost
        best = min(cost, best)
    return best


def plan(spec, *, trace_regions=None, guidance=None, via_window=None, local_grid=None):
    geometry_dependency()
    from shapely.geometry import Point, LineString
    if spec.get('schema') != 'easyeda-local-route-input/v1' or spec.get('unit') != 'mm':
        raise Unsupported('Expected easyeda-local-route-input/v1 and mm')
    if not spec.get('sourceRevision') or not spec.get('net'):
        raise Unsupported('Explicit sourceRevision and net required')
    net, width = spec['net'], number(spec['width'], True)
    grid, edge = number(spec['grid'], True), number(spec['edgeClearance'])
    via_d, via_h = number(spec['viaDiameter'], True), number(spec['viaHole'], True)
    drill_pad_clearance = number(spec['viaDrillToSmdClearance'])
    drill_hole_clearance = number(spec['viaHoleToHoleClearance'])
    via_cost = number(spec['viaCost'], True)
    budget = spec['maxExpanded']
    if min(edge, drill_pad_clearance, drill_hole_clearance) < 0 or via_h >= via_d or type(budget) is not int or budget < 1:
        raise Unsupported('Invalid edge/via/budget')
    board = polygon(spec['board'])
    clearances = spec['clearanceByNet']
    for v in clearances.values():
        number(v, True)
    # Older single-net inputs specify only the required gaps to foreign nets.
    # Where both nets declare minimum gaps, the more restrictive one wins.
    def required_gap(key):
        return max(clearances[key], clearances.get(net, 0))

    prefer_simple = spec.get('preferSimple45', True)
    mode = spec.get('gridHeuristic', 'octile-exits')
    if mode not in ('euclidean', 'octile-exits'):
        raise Unsupported('gridHeuristic must be euclidean or octile-exits')
    allow_vias = spec.get('allowVias', True)
    if type(allow_vias) is not bool:
        raise Unsupported('allowVias must be boolean')
    if type(prefer_simple) is not bool:
        raise Unsupported('preferSimple45 must be boolean')
    copper = spec['copper']
    byid = {o['id']: o for o in copper}
    if len(byid) != len(copper):
        raise Unsupported('Duplicate copper ids')
    parsed = {o['id']: core(o) for o in copper}
    for o in copper:
        if not o['layers'] or any(type(l) is not int or l not in (1, 2) for l in o['layers']):
            raise Unsupported('Copper layer must be 1 or 2')
    terminals = []
    for ident in (spec['fromPadId'], spec['toPadId']):
        o = byid[ident]
        if o['kind'] != 'pad' or o['net'] != net:
            raise Unsupported('Terminals must be actual pads on specified net')
        terminals.append(o)
    start, goal = [(number(o['x']), number(o['y'])) for o in terminals]
    if start == goal:
        raise Unsupported('Coincident terminal centers require pad/barrel analysis, not a planar route')
    foreign = {1: [], 2: []}
    drill_obstacles = []
    for o in copper:
        g, radius = parsed[o['id']]
        tolerance = number(o.get('geometryTolerance', 0))
        if tolerance < 0:
            raise Unsupported('Negative copper geometry tolerance')
        if o['kind'] == 'pad' and len(o['layers']) == 1:
            drill_obstacles.append((g, radius + tolerance + drill_pad_clearance))
        if o['net'] == net:
            continue
        key = o['net'] if o['net'] is not None else 'NC'
        if key not in clearances:
            raise Unsupported('Missing clearance for foreign net: ' + str(key))
        for layer in o['layers']:
            foreign[layer].append((g, radius + required_gap(key) + tolerance))
    keepouts = []
    for o in spec['keepouts']:
        clearance = number(o['clearance'])
        if clearance < 0:
            raise Unsupported('Negative mechanical clearance')
        g, radius = core(o)
        keepouts.append((g, radius + clearance))
    # Same-net plated holes allow copper overlap but still block new drills.
    for h in spec['holes']:
        g, radius = core(h)
        drill_obstacles.append((g, radius + drill_hole_clearance))
        if type(h['plated']) is not bool:
            raise Unsupported('Explicit hole plating required')
        if h['plated'] and h['net'] == net:
            continue
        key = h['net'] if h['net'] is not None else 'NC'
        clearance = number(h['clearance']) if not h['plated'] else required_gap(key)
        if clearance < 0:
            raise Unsupported('Negative hole clearance')
        keepouts.append((g, radius + clearance))
    clearance_at = {l: distance_index(foreign[l] + keepouts) for l in (1, 2)}
    drill_gap = distance_index(drill_obstacles)
    edge_line = board.boundary

    def segment_margin(a, b, layer, rank=False):
        center = LineString([a, b]) if a != b else Point(a)
        if not board.covers(center):
            return -math.inf
        if trace_regions is not None and not trace_regions[layer].covers(center):
            return -math.inf
        return min(center.distance(edge_line) - edge - width / 2,
                   clearance_at[layer](center, width / 2, rank))

    def safe_segment(a, b, layer):
        return segment_margin(a, b, layer) >= 0

    def safe_via(pt):
        center = Point(pt)
        if trace_regions is not None and (via_window is None or not via_window(center)):
            return False
        if not board.covers(center) or center.distance(edge_line) < via_d / 2 + edge:
            reason = 'boardEdge'
        elif drill_gap(center, via_h / 2) < 0:
            reason = 'drillSpacing'
        elif any(clearance_at[l](center, via_d / 2) < 0 for l in (1, 2)):
            reason = 'outerClearance'
        else:
            reason = 'passed'
        return via_window.record(reason, center) if via_window is not None else reason == 'passed'

    left, bottom, right, top = board.bounds
    if 'gridPhase' in spec:
        from paired_search import phase_offset
        dx, dy = phase_offset(spec['gridPhase'])
        left += dx * grid
        bottom += dy * grid
        if left > right or bottom > top:
            raise Unsupported('Shifted grid misses the board')
    nx, ny = math.floor((right - left) / grid), math.floor((top - bottom) / grid)
    offset_x = offset_y = 0
    cap = spec.get('maxGridNodes', 2000000)
    if (nx + 1) * (ny + 1) * 2 > cap:
        if local_grid is None:
            raise Unsupported('Grid exceeds explicit/default 2M node cap; refine region or grid')
        from paired_search import local_window
        (offset_x, xmax), (offset_y, ymax) = local_window(
            (left, bottom, right, top), start, goal, grid, cap)
        nx, ny = xmax - offset_x, ymax - offset_y
        local_grid.update(xIndices=[offset_x, xmax], yIndices=[offset_y, ymax],
                          nodes=(nx+1)*(ny+1)*2, limit=cap)

    if prefer_simple:
        # One bounded direct trial per connection. Test both elbow orders on
        # shared faces, keeping the first on ties so direction remains useful.
        best = None
        for layer in terminals[0]['layers']:
            if layer not in terminals[1]['layers']:
                continue
            for points in simple_paths(start, goal):
                margin = min(segment_margin(a, b, layer, rank=True) for a, b in zip(points, points[1:]))
                if margin >= 0 and (best is None or margin > best[0] + 1e-9):
                    best = margin, layer, points
        if best:
            _, layer, points = best
            track = dict(net=net, layer=layer, width=width, points=[list(p) for p in points])
            return result(spec, 'CANDIDATE', [track], [], 1, None, 'simple45')

    def xy(n):
        return (left + (n[0] + offset_x) * grid, bottom + (n[1] + offset_y) * grid)

    def near(pt, layers):
        ix = round((pt[0] - left) / grid) - offset_x
        iy = round((pt[1] - bottom) / grid) - offset_y
        return [(i, j, l) for l in layers for i in range(max(0, ix - 1), min(nx, ix + 1) + 1)
                for j in range(max(0, iy - 1), min(ny, iy + 1) + 1)]

    starts = [n for n in near(start, terminals[0]['layers']) if safe_segment(start, xy(n), n[2])]
    ends = {n for n in near(goal, terminals[1]['layers']) if safe_segment(xy(n), goal, n[2])}
    leads = [{}, {}]
    if guidance is not None:
        # A narrow lead may exit parallel to a QFN pad before snapping to the grid.
        for side, (point, table) in enumerate(((start, starts), (goal, ends))):
            if table:
                continue
            pad = terminals[side]
            reach = min(10, math.ceil(max(pad['width'], pad['height']) / (2*grid))+3)
            for i in range(2, reach+1):
                for dx,dy in [(1,0),(-1,0),(0,1),(0,-1)]:
                    n0=(round((point[0]-left)/grid)+i*dx-offset_x,
                        round((point[1]-bottom)/grid)+i*dy-offset_y)
                    if not 0<=n0[0]<=nx or not 0<=n0[1]<=ny: continue
                    for layer in pad['layers']:
                        n=(*n0,layer)
                        for path in simple_paths(point,xy(n)):
                            if all(safe_segment(a,b,layer) for a,b in zip(path,path[1:])):
                                leads[side][n]=[list(p) for p in path]
                                if side:table.add(n)
                                else:table.append(n)
                                break
    if not starts or not ends:
        return result(spec, 'BLOCKED', [], [], 0, 'terminal_exit_blocked')
    use_pair = (allow_vias and getattr(guidance, "paired", False)
                and (trace_regions is None or
                     (via_window is not None and via_window.cap == 2
                      and len(terminals[0]['layers']) == 1
                      and terminals[0]['layers'] == terminals[1]['layers'])))
    if use_pair:
        from paired_search import search
        path, expanded, reason = search(
            starts, ends, start, goal, xy, nx, ny, grid, via_cost, budget,
            safe_segment, safe_via, max(via_window.pitch if via_window else via_d,
                                        via_h + drill_hole_clearance),
            guidance,
        )
        if path is None:
            return result(spec, 'BLOCKED', [], [], expanded, reason)
    else:
        count = itertools.count()
        heap, costs, parent = [], {}, {}
        exits = [(*q, math.dist(xy(q), goal)) for q in sorted(ends)
                 if allow_vias or q[2] in terminals[0]['layers']]
        if not exits:
            return result(spec, 'BLOCKED', [], [], 0, 'no_shared_layer')

        def push(n, cost):
            if mode == 'octile-exits':
                h = exit_estimate(n, exits, grid, via_cost)
                # Equal-length grid sequences differ by a few floating-point ulps.
                # Break sub-nanometre ties toward the terminal, then by insertion order.
                priority, tie = round(cost+h*(guidance.weight if guidance is not None else 1), 10), h
            else:
                priority, tie = cost + math.dist(xy(n), goal), 0
            heapq.heappush(heap, (priority, tie, next(count), cost, n))

        # Track the via count separately so a cheap path which has already spent
        # the allowance cannot evict a still usable path at the same grid cell.
        # Keep one history per count and cell, not all possible via placements.
        drilled = {}
        chains = {}
        def can_switch(n):
            if via_window is not None:
                pitch, cap = via_window.pitch, via_window.cap
                if n[3] >= cap or (n[3]+1 == cap and 3-n[2] not in terminals[1]['layers']):
                    return False
                if any(math.dist(xy(n), q) <= pitch + 1e-8 for q in drilled[n]):
                    return False
            return safe_via(xy(n))

        for n in starts:
            if via_window is not None:
                n = (*n, 0)
                drilled[n] = ()
                chains[n] = (n[:3], None)
            cost = math.dist(start, xy(n))
            costs[n] = cost; parent[n] = None
            push(n, cost)
        expanded, found = 0, None
        while heap and expanded < budget:
            _, _, _, cost, n = heapq.heappop(heap)
            if cost != costs[n]:
                continue
            expanded += 1
            if n[:3] in ends:
                found = n
                break
            neighbors = [(n[0] + dx, n[1] + dy, n[2]) for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1))]
            other = (n[0], n[1], 3 - n[2])
            if via_window is not None:
                neighbors = [(*q, n[3]) for q in neighbors]
                other = (*other, n[3]+1)
            if allow_vias and cost + via_cost + 1e-10 < costs.get(other, math.inf) and can_switch(n):
                neighbors.append(other)
            for q in neighbors:
                if not (0 <= q[0] <= nx and 0 <= q[1] <= ny):
                    continue
                switch = q[2] != n[2]
                newcost = cost + (via_cost if switch else math.dist(xy(n), xy(q)))
                if guidance is not None:
                    newcost += guidance.penalty(xy(q),q[2],parent[n],n,q,grid)
                if newcost + 1e-10 >= costs.get(q, math.inf):
                    continue
                if not switch and not safe_segment(xy(n), xy(q), n[2]):
                    continue
                costs[q] = newcost; parent[q] = n
                if via_window is not None:
                    drilled[q] = drilled[n] + (xy(n),) if switch else drilled[n]
                    # Weighted search can re-open a parent later. Preserve exactly
                    # the chain whose drill positions were checked for this node.
                    chains[q] = (q[:3], chains[n])
                push(q, newcost)
        if found is None:
            return result(spec, 'BLOCKED', [], [], expanded, 'budget_exhausted' if heap else 'no_path_at_fixed_width_and_grid')
        path = []
        if via_window is not None:
            link = chains[found]
            while link:
                n, link = link
                path.append(n)
        else:
            n = found
            while n is not None:
                path.append(n); n = parent[n]
        path.reverse()
    tracks, vias = [], []
    pts, layer = [list(start)], path[0][2]
    if leads[0]:pts=leads[0][path[0]][:-1]
    for n in path:
        pt = list(xy(n))
        if n[2] != layer:
            if len(pts) >= 2:
                tracks.append({'net': net, 'layer': layer, 'width': width, 'points': pts})
            vias.append({'net': net, 'x': pt[0], 'y': pt[1], 'diameter': via_d, 'hole': via_h})
            pts, layer = [pt], n[2]
        elif pt != pts[-1]:
            pts.append(pt)
    if leads[1]:pts.extend(reversed(leads[1][path[-1]][1:-1]))
    if list(goal) != pts[-1]:
        pts.append(list(goal))
    if len(pts) >= 2:
        tracks.append({'net': net, 'layer': layer, 'width': width, 'points': pts})
    for i, a in enumerate(vias):
        for j, b in enumerate(vias[i + 1:], i + 1):
            gap = math.dist((a['x'], a['y']), (b['x'], b['y'])) - (a['hole'] + b['hole']) / 2
            if gap <= drill_hole_clearance + 1e-8:
                blocked = result(spec, 'BLOCKED', [], [], expanded, 'via_pair_clearance')
                blocked['conflict'] = {'viaIndices': [i, j], 'centers': [[a['x'], a['y']], [b['x'], b['y']]],
                                       'holeEdgeGap': gap, 'requiredGap': drill_hole_clearance}
                return blocked
    # Recheck complete exported candidate, not just the graph nodes.
    remaining = 64
    for t in tracks:
        pts = compact(t['points'])
        if prefer_simple and remaining >= 3:
            limit = min(32, remaining)
            remaining -= min(len(pts), limit)
            pts = regularize(pts, lambda a, b: safe_segment(a, b, t['layer']), limit)
        t['points'] = pts
    if any(not safe_segment(tuple(a), tuple(b), t['layer']) for t in tracks for a, b in zip(t['points'], t['points'][1:])) or any(not safe_via((v['x'], v['y'])) for v in vias):
        raise Unsupported('Candidate failed final geometric recheck')
    return result(spec, 'CANDIDATE', tracks, vias, expanded, None,
                  'paired-grid' if use_pair else 'grid')


def result(spec, status, tracks, vias, expanded, reason, method='grid'):
    edges = [(a, b) for t in tracks for a, b in zip(t['points'], t['points'][1:])]
    oblique = sum(min(abs(x), abs(y), abs(abs(x) - abs(y))) > 1e-8
                  for a, b in edges for x, y in [(b[0]-a[0], b[1]-a[1])])
    return {'schema': SCHEMA, 'status': status, 'sourceRevision': spec['sourceRevision'], 'unit': 'mm',
            'method': method, 'gridHeuristic': spec.get('gridHeuristic', 'octile-exits'),
            'metrics': {'lengthMm': math.fsum(math.dist(a, b) for a, b in edges),
            'segments': len(edges), 'bends': len(edges)-len(tracks), 'vias': len(vias),
            'non45Segments': oblique} if status == 'CANDIDATE' else None,
            'net': spec['net'], 'fromPadId': spec['fromPadId'], 'toPadId': spec['toPadId'],
            'requestedWidth': spec['width'], 'tracks': tracks, 'vias': vias, 'expanded': expanded, 'reason': reason,
            'widthFallbackUsed': False, 'limits': ['One fixed-width connection only; no layout, loop, impedance or current approval.',
             'Complete current geometry required; existing same-net copper is allowed but not implicitly considered connected.',
             'No via-in-SMD-pad or automatic existing-PTH reuse; new drills avoid all supplied holes.',
             'Grid failure does not prove no physical route exists. No automatic deletion, ripping or live write.',
             'New-via pair clearance is checked after search; a conflict returns BLOCKED rather than searching every path history.',
             'Write back only against sourceRevision, then rebuild planes and audit actual copper plus native DRC.']}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('input', type=Path)
    p.add_argument('--out', type=Path, required=True)
    a = p.parse_args()
    try:
        if a.out.resolve() == a.input.resolve() or a.out.is_symlink() or (a.out.exists() and a.out.stat().st_nlink > 1):
            raise Unsupported('Output must not overwrite/alias input')
        if a.out.exists() and json.loads(a.out.read_text('utf-8')).get('schema') != SCHEMA:
            raise Unsupported('Refusing to overwrite unrelated file')
        data = a.input.read_bytes()
        r = plan(json.loads(data.decode('utf-8-sig')))
        if data != a.input.read_bytes():
            raise Unsupported('Input changed during routing')
        r['inputs'] = {str(a.input.resolve()): hashlib.sha256(data).hexdigest()}
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(r, ensure_ascii=False, indent=2), 'utf-8')
        print(json.dumps({'status': r['status'], 'tracks': len(r['tracks']), 'vias': len(r['vias']), 'reason': r['reason']}))
        return 0 if r['status'] == 'CANDIDATE' else 1
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print('ERROR: ' + str(exc), file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
