"""Fixed-index SculptAgent brushes. No Maya imports, topology writes or file I/O.

Points and faces are indexed by their original positions. Faces are never
triangulated in the asset. Temporary triangles serve only the normal and
local orientation tests. A safe local edit can still intersect another limb.
"""

import hashlib
import heapq
import json
import math


_MM = {"mm": 1, "cm": 10, "m": 1000}
_FIELDS = {"unit", "topology_sha256", "max_mm", "allow", "locked", "ops"}
_ARGS = {"move": "delta_mm", "inflate": "amount_mm", "smooth": "strength",
         "relax": "strength"}


def topology_hash(points, faces):
    """SculptAgent 0.1 signature includes face order, winding and corner IDs."""
    data = json.dumps([len(points), faces], separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("ascii")).hexdigest()


def _number(value, low, high, label):
    # Bounds reject infinities, NaN and unrepresentably large integers.
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError(f"{label} must be a number in [{low}, {high}]")
    return float(value)


def _ids(values, count, label):
    if type(values) is not list or any(
        type(i) is not int or not 0 <= i < count for i in values
    ):
        raise ValueError(f"{label} must be a list of zero-based vertex IDs")
    unique = set(values)
    if len(unique) != len(values):
        raise ValueError(f"Duplicate vertex ID in {label}")
    return unique


def _triangles(face):
    yield face[0], face[1], face[2]
    if len(face) == 4:
        yield face[0], face[2], face[3]


def _cross(points, triangle):
    a, b, c = (points[i] for i in triangle)
    x, y, z = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    u, v, w = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    return y*w - z*v, z*u - x*w, x*v - y*u


def _dot(a, b):
    return a[0]*b[0] + a[1]*b[1] + a[2]*b[2]


def validate_mesh(points, faces):
    """Validate indexed triangle/quad data without welding or sorting it."""
    if not all(isinstance(seq, (tuple, list)) and seq for seq in (points, faces)):
        raise ValueError("Expected nonempty point and face arrays")
    for i, point in enumerate(points):
        if not isinstance(point, (tuple, list)) or len(point) != 3:
            raise ValueError(f"Expected XYZ at vertex {i}")
        for v in point:
            _number(v, -1e8, 1e8, "Coordinate")
    for index, face in enumerate(faces):
        if (not isinstance(face, (tuple, list)) or len(face) not in (3, 4)
                or any(type(i) is not int or not 0 <= i < len(points) for i in face)
                or len(set(face)) != len(face)):
            raise ValueError(f"Invalid triangle or quad at face {index}")
        for triangle in _triangles(face):
            if math.hypot(*_cross(points, triangle)) <= 1e-12:
                raise ValueError(f"Degenerate triangle at face {index}")


def _read_op(op, count, active, limit):
    if type(op) is not dict or type(op.get("type")) is not str:
        raise ValueError("Each operation must name a brush type")
    brush = op["type"]
    arg = _ARGS.get(brush)
    if arg is None or set(op) != {"type", "seeds", "radius_mm", arg}:
        raise ValueError(f"Unknown brush or invalid fields for {brush!r}")
    seeds = _ids(op["seeds"], count, "seeds")
    if not seeds or not seeds <= active:
        raise ValueError("Brush seeds must be allowed and unlocked")
    radius = _number(op["radius_mm"], 1e-6, 10000, "radius_mm")
    value = op[arg]
    if brush == "move":
        if type(value) is not list or len(value) != 3:
            raise ValueError("delta_mm must have exactly three components")
        value = tuple(_number(x, -limit, limit, arg) for x in value)
    elif brush == "inflate":
        value = _number(value, -limit, limit, arg)
    else:
        value = _number(value, 0, 1, arg)
    return brush, seeds, radius, value


def _read_plan(plan, points, faces):
    if type(plan) is not dict or set(plan) != _FIELDS:
        raise ValueError("Expected unit, topology_sha256, max_mm, allow, locked and ops")
    if plan["topology_sha256"] != topology_hash(points, faces):
        raise ValueError("Topology mismatch: vertex count or ordered face indices changed")
    if type(plan["unit"]) is not str or plan["unit"] not in _MM:
        raise ValueError("Expected unit mm, cm or m")
    limit = _number(plan["max_mm"], 1e-6, 10, "max_mm")
    count = len(points)
    locked = _ids(plan["locked"], count, "locked")
    active = _ids(plan["allow"], count, "allow") - locked
    if not active or type(plan["ops"]) is not list or not 1 <= len(plan["ops"]) <= 32:
        raise ValueError("Provide an active region and 1-32 operations")
    operations = [_read_op(op, count, active, limit) for op in plan["ops"]]
    return _MM[plan["unit"]], limit, locked, active, operations


def _neighborhood(base, faces, active):
    # Only polygon edges carry brush weights; temporary diagonals do not.
    # Keep all one-ring neighbors as read-only boundary conditions for smoothing.
    edges = {i: {} for i in active}
    incident = {i: [] for i in active}
    alternate = {i: [] for i in active}
    for face in faces:
        if active.isdisjoint(face):
            continue
        for i, j in zip(face, face[1:] + face[:1]):
            length = math.dist(base[i], base[j])
            if i in active:
                edges[i][j] = length
            if j in active:
                edges[j][i] = length
        for triangle in _triangles(face):
            for i in triangle:
                if i in active:
                    incident[i].append(triangle)
        if len(face) == 4:
            # Screen the other diagonal too. A concave fold can be invisible
            # in the main triangle fan. Keep normal and falloff math unchanged.
            a, b, c, d = face
            for tri in ((b, c, d), (b, d, a)):
                if math.hypot(*_cross(base, tri)) > 1e-12:
                    for i in tri:
                        if i in active:
                            alternate[i].append(tri)
    return edges, incident, alternate


def _falloff(edges, seeds, radius):
    """Multi-source shortest paths on the original allowed subgraph, in mm."""
    distances = {i: 0.0 for i in seeds}
    queue = [(0.0, i) for i in seeds]
    heapq.heapify(queue)
    while queue:
        d, i = heapq.heappop(queue)
        if d != distances[i]:
            continue
        for j, step in edges[i].items():
            candidate = d + step
            if j in edges and candidate < distances.get(j, radius):
                distances[j] = candidate
                heapq.heappush(queue, (candidate, j))

    weights = {}
    for i, d in distances.items():
        t = d / radius
        weights[i] = (1 - t)**2 * (1 + 2*t)
    # SculptAgent's three Jacobi passes soften direction bias on quad grids.
    # They only redistribute weight within the initial support.
    for _ in range(3):
        previous = weights.copy()
        for i in distances.keys() - seeds:
            neighbors = edges[i]
            if len(neighbors) >= 3 and sum(j in previous for j in neighbors) >= 2:
                mean = sum(previous.get(j, 0.0) for j in neighbors) / len(neighbors)
                weights[i] = (previous[i] + mean) * 0.5
    return weights


def _unit_normal(points, triangles, i):
    vectors = (_cross(points, tri) for tri in triangles)
    summed = tuple(map(sum, zip(*vectors)))
    length = math.hypot(*summed)
    if length <= 1e-12:
        raise ValueError(f"Undefined normal at vertex {i}")
    return tuple(x / length for x in summed)


def _offset(brush, value, i, points, edges, incident):
    if brush == "move":
        return value
    if brush == "inflate":
        return tuple(value*x for x in _unit_normal(points, incident[i], i))
    ring = edges[i]
    offset = tuple(
        value * (sum(points[j][k] for j in ring) / len(ring) - points[i][k])
        for k in range(3)
    )
    if brush == "relax":
        # Project a single Laplacian step onto the current tangent plane.
        n = _unit_normal(points, incident[i], i)
        height = _dot(offset, n)
        return tuple(offset[k] - height*n[k] for k in range(3))
    return offset


def _check_step(base, previous, current, touched):
    for tri in touched:
        start = _cross(base, tri)
        end = _cross(current, tri)
        if math.hypot(*end) <= max(1e-12, 1e-6 * math.hypot(*start)):
            raise ValueError(f"Near-degenerate triangle {tri}")
        if _dot(start, end) <= 0 or _dot(_cross(previous, tri), end) <= 0:
            raise ValueError(f"Flipped or steep triangle {tri}")


def edit(points, faces, plan):
    """Return (full indexed XYZ list in input units, metrics), or raise ValueError.

    All displacements and radii use millimeters. A vertex's cumulative path
    length, including reversed steps, is bounded by the plan's max_mm.
    """
    validate_mesh(points, faces)
    scale, limit, locked, active, operations = _read_plan(plan, points, faces)
    base = [tuple(x * scale for x in xyz) for xyz in points]
    edges, incident, alternate = _neighborhood(base, faces, active)
    current = base
    travel = [0.0] * len(points)
    checked = set()
    for brush, seeds, radius, value in operations:
        previous = current
        current = previous.copy()
        touched = set()
        secondary = set()
        for i, weight in _falloff(edges, seeds, radius).items():
            if not incident[i]:
                raise ValueError(f"Isolated vertex {i}")
            delta = _offset(brush, value, i, previous, edges, incident)
            current[i] = tuple(p + weight*d for p, d in zip(previous[i], delta))
            travel[i] += math.dist(previous[i], current[i])
            if travel[i] > limit + 1e-9:
                raise ValueError(f"Cumulative displacement exceeds max_mm at vertex {i}")
            touched.update(incident[i])
            secondary.update(alternate[i])
        _check_step(base, previous, current, touched)
        _check_step(base, previous, current, secondary)
        checked.update(touched)

    # Preserve unedited coordinates bit for bit, even for non-binary unit scales.
    result = [tuple(xyz) for xyz in points]
    changed = 0
    peak = 0.0
    for i, xyz in enumerate(current):
        if xyz == base[i]:
            continue
        if i not in active:
            raise ValueError(f"Protected vertex {i} changed")
        result[i] = tuple(
            x / scale if x != base[i][k] else points[i][k]
            for k, x in enumerate(xyz)
        )
        changed += result[i] != tuple(points[i])
        peak = max(peak, math.dist(result[i], points[i]) * scale)
    return result, {
        "vertices": len(points), "faces": len(faces),
        "topology_sha256": plan["topology_sha256"],
        "changed_vertices": changed, "locked_vertices": len(locked),
        "protected_vertices": len(points) - len(active), "protected_changed": 0,
        "max_mm": peak, "max_travel_mm": max(travel),
        "checked_triangles": len(checked), "flip_or_degenerate_flags": 0,
        "self_intersection_checked": False,
    }
