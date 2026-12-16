"""Artist-authored MetaHuman regions. Never guess indices from a body type."""
from . import session


def _key(data, lod):
    identity = data["identity"]
    return dict(uuid=identity["uuid"], dag=identity["dag"], uv_sha256=identity["uv_sha256"],
                topology_sha256=session.topology_hash(data["points"], data["faces"]), lod=lod)


def profile(data):
    session._verify(data)
    return dict(schema="visculpt.maya.region/1", key=_key(data, data["lod"]),
                region=data["region"], allow=data["allow"], seeds=data["seeds"],
                locked=data["locked"])


def reuse(capture, value, lod, max_mm):
    """Reuse masks on the same tracked shape across poses, never reuse its coordinates."""
    if (value.get("schema") != "visculpt.maya.region/1"
            or value.get("key") != _key(capture, lod)):
        raise ValueError("Region belongs to another shape, UV layout, topology or LOD")
    # Keep user-selected travel budget. Always recompute open-edge protection.
    return session.prepare(dict(capture, allow=value["allow"]), value["seeds"],
                           value["locked"], max_mm, value["region"], lod)


def from_marks(capture, seed_capture, lock_capture, max_mm, region, lod):
    if seed_capture is None:
        raise ValueError("请先记录笔心顶点。")
    for mark in (seed_capture, lock_capture):
        if mark is not None and any(mark[k] != capture[k] for k in ("identity", "points", "faces")):
            raise ValueError("记录顶点后模型或帧发生变化，请清空标记并重选。")
    return session.prepare(capture, seed_capture["allow"],
                           lock_capture["allow"] if lock_capture else [], max_mm, region, lod)
