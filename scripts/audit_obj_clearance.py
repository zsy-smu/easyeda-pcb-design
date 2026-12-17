"""Inspect exported OBJ/ZIP in mm. Resolve closed solids with optional Manifold3D."""
from collections import defaultdict
from io import BytesIO
from itertools import combinations
import math
from zipfile import ZipFile, BadZipFile
from pcb_study import check, key, num, run


def groups(raw, mode, scale):
    if raw.startswith(b"PK"):
        try:
            with ZipFile(BytesIO(raw)) as z:
                obj, = [o for o in z.infolist() if o.filename.lower().endswith(".obj")]
                check(obj.file_size <= 128000000 and not obj.flag_bits & 1, "Large/encrypted OBJ")
                raw = z.read(obj)
        except (BadZipFile, RuntimeError, NotImplementedError) as e:
            raise ValueError("Invalid OBJ archive") from e
    check(mode in ("o", "g", "islands") and len(raw) <= 128000000, "Unknown OBJ grouping or file too large")
    xyz, triangles, name = [], defaultdict(list), ""
    for line in raw.decode("utf-8-sig").splitlines():
        fields = line.partition("#")[0].split()
        if not fields:
            continue
        tag, vals = fields[0], fields[1:]
        if tag == mode and mode != "islands":
            name = key(" ".join(vals))
        elif tag == "v":
            pt = tuple(float(v)*scale for v in vals)
            check(len(pt) == 3 and all(math.isfinite(x) and abs(x) < 1e6 for x in pt), "Invalid XYZ")
            xyz.append(pt)
        elif tag == "f":
            check(len(vals) == 3 and (name or mode == "islands"), "Select named groups or islands, triangulated faces")
            idx = [int(v.split("/")[0]) for v in vals]
            ids = [i-1 if i > 0 else len(xyz)+i for i in idx]
            check(len(set(ids)) == 3 and all(0 <= i < len(xyz) for i in ids), "Invalid triangle")
            triangles[name].append(tuple(xyz[i] for i in ids))
        else:
            check(tag in ("o", "g", "usemtl", "mtllib", "vn", "vt", "s"), "Unsupported OBJ record "+tag)
    check(triangles, "No geometry")
    if mode == "islands":
        # Weld equal coordinates. Shared contact may merge bodies, so require
        # explicit island identification and completeness before disposition.
        faces = triangles.pop("")
        parent, owner = list(range(len(faces))), {}

        def root(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i
        for i, tri in enumerate(faces):
            for pt in tri:
                parent[root(i)] = root(owner.setdefault(pt, i))
        labels = {}
        for i, tri in enumerate(faces):
            triangles[labels.setdefault(root(i), "island"+str(len(labels)+1))].append(tri)
    return triangles


def solid(tris):
    try:
        import numpy as np
        import manifold3d as m
    except ImportError:
        return None
    lut = {}
    faces = [[lut.setdefault(p, len(lut)) for p in tri] for tri in tris]
    mesh = m.Mesh(vert_properties=np.array(list(lut), dtype=np.float32), tri_verts=np.array(faces, dtype=np.uint32))
    obj = m.Manifold(mesh)
    if obj.status() == m.Error.NoError and not obj.is_empty() and obj.volume() > 0:
        return obj
    return None


def solve(model, job):
    check(job["schema"] == "easyeda-obj-audit/v1", "Wrong OBJ job")
    meshes = groups(model, job["mode"], num(job["mmPerUnit"], positive=True))
    gap = num(job["clearanceMm"])
    expected = set(map(key, job["expectedRefs"]))
    refs = {key(g): key(v) for g, v in job["mapping"].items()}
    check(len(expected) == len(job["expectedRefs"]) >= 2 and set(refs.values()) <= expected,
          "Supply complete expected assembly references")
    bounds, objects, issues = {}, {}, []
    for name, tris in meshes.items():
        bounds[name] = [(min(a), max(a)) for a in zip(*(p for t in tris for p in t))]
        if name not in refs:
            issues.append(dict(group=name, reason="unmapped"))
            continue
        objects[name] = solid(tris)
        if objects[name] is None:
            issues.append(dict(group=name, reason="open mesh, inconsistent orientation or missing engine"))
    for name in sorted(set(refs)-set(meshes)):
        issues.append(dict(group=name, reason="missing group"))
    for ref in sorted(expected-{refs[k] for k in objects}):
        issues.append(dict(ref=ref, reason="missing model"))
    check(len(objects) <= 2000, "Partition assembly before running pair search")
    collisions, tested = [], 0
    for a, b in combinations(objects, 2):
        if refs[a] == refs[b]:
            continue
        intervals = [(max(x, u), min(y, v)) for (x, y), (u, v) in zip(bounds[a], bounds[b])]
        lower = math.sqrt(sum(max(0, l-h)**2 for l, h in intervals))
        if lower > gap+1e-7:
            continue
        tested += 1
        info = dict(groups=[a, b], refs=[refs[a], refs[b]], boxDistanceMm=lower)
        if objects[a] is None or objects[b] is None:
            issues.append(dict(info, reason="box proximity only"))
            continue
        overlap = objects[a] ^ objects[b]
        import manifold3d as m
        if overlap.status() != m.Error.NoError:
            issues.append(dict(info, reason="boolean operation failed"))
        elif overlap.volume() > 1e-8:
            collisions.append(dict(info, volumeMm3=overlap.volume()))
        elif gap > 0 or min(h-l for l, h in intervals) <= 1e-7:
            issues.append(dict(info, reason="possible contact or insufficient clearance"))
    return dict(status="FAIL" if collisions else "HOLD" if issues else "PASS", boxesMm=bounds,
                collisions=collisions, review=issues, nearbyPairs=tested,
                scope="Supplied static triangles only. Positive volume is interference. Near boxes require review. "
                      "Verify model coverage, connector travel, cable bend and intentional contacts separately.")


if __name__ == "__main__":
    raise SystemExit(run(__doc__, ("model", "job"), solve, binary=("model",)))
