"""Migrate an approved SculptAgent 0.1 world-cm v/f OBJ and plan offline.

Pass the original --snapshot for Maya exports. Without it, the caller is
trusting the whole local plan, including masks and brush centers. A topology
hash alone cannot establish asset identity, pose or scope.
"""
import argparse
import hashlib
from pathlib import Path

from visculpt_maya import session
from visculpt_maya.geometry import topology_hash


def _read_obj(raw):
    points, faces = [], []
    for line_no, line in enumerate(raw.decode("utf-8-sig").splitlines(), 1):
        fields = line.partition("#")[0].split()
        if not fields:
            continue
        tag, values = fields[0], fields[1:]
        if tag == "v" and len(values) == 3:
            points.append(tuple(map(float, values)))
        elif tag == "f" and len(values) in (3, 4):
            if not all(s.isascii() and s.isdecimal() and 1 <= int(s) <= len(points)
                       for s in values):
                raise ValueError(f"Expected positive, existing OBJ vertex IDs on line {line_no}")
            faces.append([int(s) - 1 for s in values])
        else:
            raise ValueError(f"Expected a SculptAgent v/f-only OBJ on line {line_no}")
    return points, faces


def _centers(ops):
    ids = set()
    for op in ops:
        if (type(op) is not dict or type(op.get("seeds")) is not list
                or any(type(i) is not int for i in op["seeds"])):
            raise ValueError("Expected integer seeds for every operation")
        ids.update(op["seeds"])
    return sorted(ids)


def migrate(source, plan_path, folder, *, snapshot=None, topology_sha256=None):
    raw = Path(source).read_bytes()
    checksum = hashlib.sha256(raw).hexdigest()
    points, faces = _read_obj(raw)
    actual = topology_hash(points, faces)
    plan = session.read_json(plan_path)
    scope = {"unit", "max_mm", "allow", "locked"}
    required = scope | {"ops"}
    if (not required <= set(plan) <= required | {"topology_sha256"}
            or plan["unit"] != "cm"
            or any(type(plan[k]) is not list for k in ("allow", "locked", "ops"))):
        raise ValueError("Expected a 0.1 plan with unit cm, max_mm, allow, locked and ops")
    expected = []
    if "topology_sha256" in plan:
        expected.append(plan["topology_sha256"])
    if topology_sha256 is not None:
        expected.append(topology_sha256)

    if snapshot is not None:
        meta = session.read_json(snapshot)
        if meta.get("sha256") != checksum:
            raise ValueError("Original OBJ bytes differ from the approved snapshot")
        expected.append(meta.get("topology_sha256"))
        if any(key not in meta or session.digest(meta[key]) != session.digest(plan[key])
               for key in scope):
            raise ValueError("Plan changed the approved snapshot scope or budget")
        seeds = meta.get("seeds")
        if type(seeds) is not list:
            raise ValueError("Expected an approved snapshot seed list")
    else:
        seeds = _centers(plan["ops"])
    if not expected:
        raise ValueError("Missing topology hash. Supply --snapshot or a trusted --topology-sha256")
    if any(value != actual for value in expected):
        raise ValueError("Topology mismatch between the OBJ and a supplied hash")

    capture = dict(points=points, faces=faces, allow=plan["allow"],
                   identity={"source": "legacy_obj", "input_sha256": checksum})
    # Preserve the approved legacy scope. These files never identify a live Maya node.
    case = session.prepare(capture, seeds, plan["locked"], plan["max_mm"],
                           region="legacy", lod="unknown", protect_border=False)
    session.evaluate(case, plan["ops"])  # fail before creating output for invalid plans
    root = session.save_case(folder, case)
    return session.write_candidate(root, case, plan["ops"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input_obj", type=Path)
    parser.add_argument("plan_json", type=Path)
    parser.add_argument("new_folder", type=Path)
    parser.add_argument("--snapshot", type=Path,
                        help="Original 0.1 snapshot.json to enforce input, masks, budget and seeds")
    parser.add_argument("--topology-sha256", help="Topology hash from a trusted original report")
    args = parser.parse_args(argv)
    try:
        candidate = migrate(args.input_obj, args.plan_json, args.new_folder,
                            snapshot=args.snapshot, topology_sha256=args.topology_sha256)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(candidate)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
