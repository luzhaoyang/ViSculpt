"""Immutable-by-contract sculpt scope, proposals and portable review artifacts.

Only ops cross the planner/executor boundary. Use the in-memory capture as
authority in Maya, never a scene identifier or mask received from a model.
"""
import hashlib
import json
import uuid
from pathlib import Path

from .geometry import edit, topology_hash, validate_mesh


def _compact(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def digest(value):
    return hashlib.sha256(_compact(value)).hexdigest()


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate JSON key: " + key)
        result[key] = value
    return result


def read_json(path):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=_pairs)
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    _compact(data)  # also rejects non-finite numbers
    return data


def save_json(path, value):
    payload = _compact(value)
    with Path(path).open("xb") as file:
        file.write(payload + b"\n")


def _ids(values, n):
    if (type(values) is not list or
            any(type(i) is not int or i < 0 or i >= n for i in values)
            or len(set(values)) != len(values)):
        raise ValueError("Expected unique zero-based vertex indices in range")
    return sorted(values)


def boundary_ids(faces):
    """Open edges and edges with >2 incident faces. Not a UV seam detector."""
    counts = {}
    for face in faces:
        for i, j in zip(face, face[1:] + face[:1]):
            key = (min(i, j), max(i, j))
            counts[key] = counts.get(key, 0) + 1
    return {i for key, count in counts.items() if count != 2 for i in key}


def _seal(data):
    return digest({k: v for k, v in data.items() if k != "case_sha256"})


def prepare(capture, seeds, locked=(), max_mm=2.0, region="body", lod="LOD0",
            protect_border=True):
    """Freeze the exact frame, mesh identity, points, topology and artist's scope."""
    points, faces = capture["points"], capture["faces"]
    validate_mesh(points, faces)
    n = len(points)
    allow = _ids(capture["allow"], n)
    locks, centers = _ids(list(locked), n), _ids(list(seeds), n)
    if type(protect_border) is not bool:
        raise ValueError("Invalid boundary policy")
    if protect_border:
        locks = sorted(set(locks) | boundary_ids(faces))
    if not centers or len(allow) == n or not set(centers) <= set(allow) - set(locks):
        raise ValueError("Select a local region and keep all seeds inside unlocked vertices")
    if type(max_mm) not in (float, int) or not 1e-6 <= max_mm <= 10:
        raise ValueError("Travel budget must be in [1e-6, 10] mm")
    if not all(isinstance(s, str) and 1 <= len(s.strip()) <= 96 for s in (region, lod)):
        raise ValueError("Please specify region and LOD")
    data = dict(schema="visculpt.maya.case/1", unit="cm", points=points, faces=faces,
                identity=capture["identity"], topology_sha256=topology_hash(points, faces),
                region=region.strip(), lod=lod.strip(), allow=allow, locked=locks,
                protect_border=protect_border, seeds=centers, max_mm=max_mm)
    # Detach all nested lists from Maya's capture and normalize tuples for JSON.
    data = json.loads(_compact(data))
    data["case_sha256"] = _seal(data)
    return data


def _verify(data):
    if data.get("schema") != "visculpt.maya.case/1" or data.get("case_sha256") != _seal(data):
        raise ValueError("Case changed. Capture again.")


def plan_for(data, ops):
    return dict(unit="cm", topology_sha256=data["topology_sha256"], max_mm=data["max_mm"],
                allow=data["allow"], locked=data["locked"], ops=ops)


def evaluate(data, ops):
    _verify(data)
    if type(ops) is not list or not 1 <= len(ops) <= 32:
        raise ValueError("Expected 1 to 32 brush operations")
    approved = set(data["seeds"])
    for op in ops:
        if (type(op) is not dict or type(op.get("seeds")) is not list
                or not set(_ids(op["seeds"], len(data["points"]))) <= approved):
            raise ValueError("Brush centers must come from the captured seeds")
    result, metrics = edit(data["points"], data["faces"], plan_for(data, ops))
    if metrics["changed_vertices"] == 0 or not metrics["max_mm"] > 0:
        raise ValueError("No measurable movement. Check the region and brush settings.")
    return result, metrics


def proposal(data, ops):
    return dict(schema="visculpt.maya.proposal/1", case_sha256=data["case_sha256"], ops=ops)


def read_ops(data, path):
    """Only session-bound operations can return to a live Maya preview."""
    _verify(data)
    value = read_json(path)
    if "ops" not in value:
        raise ValueError("Missing ops")
    expected = proposal(data, value["ops"])
    if _compact(value) != _compact(expected):
        raise ValueError("Proposal belongs to another case or changes the captured scope")
    return value["ops"]


def _obj(path, points, faces):
    with path.open("x", encoding="ascii", newline="\n") as file:
        for point in points:
            file.write("v %.17g %.17g %.17g\n" % tuple(point))
        for face in faces:
            file.write("f " + " ".join(str(i + 1) for i in face) + "\n")


def _file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _views(folder, data, result):
    from .views import render
    metadata = render(folder / "views.png", data["points"], data["faces"], result,
                      data["allow"], data["locked"], data["seeds"], data["max_mm"])
    save_json(folder / "views.json", metadata)


def save_case(folder, data):
    """New folder only. Keep v0.1's v/f OBJ, plan.json and snapshot.json usable."""
    _verify(data)
    root = Path(folder)
    root.mkdir(parents=True, exist_ok=False)
    _obj(root / "input.obj", data["points"], data["faces"])
    plan = plan_for(data, [])
    save_json(root / "plan.json", plan)
    save_json(root / "snapshot.json", dict(plan, sha256=_file_hash(root / "input.obj"),
              dag=data["identity"].get("dag"), uuid=data["identity"].get("uuid"),
              seeds=data["seeds"]))
    _views(root, data, data["points"])
    save_json(root / "case.json", dict(snapshot=data, views_sha256=_file_hash(root / "views.png"),
                                        input_sha256=_file_hash(root / "input.obj")))
    return root


def load_case(folder):
    root = Path(folder)
    record = read_json(root / "case.json")
    for file, field in (("views.png", "views_sha256"), ("input.obj", "input_sha256")):
        if (root / file).is_symlink() or _file_hash(root / file) != record[field]:
            raise ValueError("Baseline file changed: " + file)
    data = record["snapshot"]
    _verify(data)
    rebuilt = prepare(data, data["seeds"], data["locked"], data["max_mm"], data["region"],
                      data["lod"], data["protect_border"])
    if rebuilt["case_sha256"] != data["case_sha256"]:
        raise ValueError("Invalid baseline metadata")
    return data


def delta_for(data, result):
    """Sparse world-space sculpt deltas in mm. Not pre-skin deltas or DNA values."""
    entries = []
    for index, (p, q) in enumerate(zip(data["points"], result)):
        if tuple(p) != tuple(q):
            entries.append([index] + [(b - a) * 10 for a, b in zip(p, q)])
    return dict(schema="visculpt.maya.delta/1", space="evaluated_world", unit="mm",
                topology_sha256=data["topology_sha256"], case_sha256=data["case_sha256"],
                vertex_count=len(result), rows=entries)


def write_candidate(folder, snapshot, ops):
    """Recompute from the original every time. No file here is a scene command."""
    root = Path(folder)
    if load_case(root)["case_sha256"] != snapshot["case_sha256"]:
        raise ValueError("Wrong output case")
    result, metrics = evaluate(snapshot, ops)
    dst = root / ("candidate-" + uuid.uuid4().hex)
    dst.mkdir()
    _obj(dst / "preview.obj", result, snapshot["faces"])
    _views(dst, snapshot, result)
    save_json(dst / "plan.json", plan_for(snapshot, ops))
    save_json(dst / "delta.json", delta_for(snapshot, result))
    save_json(dst / "report.json", dict(metrics, topology_sha256=snapshot["topology_sha256"],
              vertices=len(result), faces=len(snapshot["faces"]), case_sha256=snapshot["case_sha256"],
              candidate_sha256=digest(result), preview_sha256=_file_hash(dst / "preview.obj")))
    # Write last, so an incomplete render never produces a loadable proposal.
    save_json(dst / "proposal.json", proposal(snapshot, ops))
    return dst
