"""Maya 2023/2026 API 2.0 adapter. Evaluated geometry in world centimetres.

The only writable geometry is a new unconnected mesh. API edits are not Maya
undo commands. Keep the returned path and explicitly discard the static copy.
"""
import hashlib
import json
import math
import threading
import uuid

import maya.api.OpenMaya as om
import maya.cmds as cmds


# Session-only handles, never names/prefixes alone, authorize preview removal.
_owned = {}
# Maya commonly stores polygon points as floats. Reject excessive rounding on
# changed points. Untouched local positions are copied without a round trip.
_READBACK_CM = 2e-5


def _main():
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("Run ViSculpt on the Maya main thread.")


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _digest(data):
    encoded = json.dumps(data, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _shape(name):
    _require(isinstance(name, str) and name.startswith("|"), "Expected full shape DAG path.")
    selection = om.MSelectionList()
    try:
        selection.add(name)
    except RuntimeError as exc:
        raise ValueError("Source is missing or ambiguous. Capture again.") from exc
    _require(selection.length() == 1, "Ambiguous mesh path.")
    path = selection.getDagPath(0)
    _require(path.fullPathName() == name and path.node().hasFn(om.MFn.kMesh),
             "Source mesh path changed.")
    return path


def _uv_digest(mesh):
    table = []
    for name in mesh.getUVSetNames():
        u, v = mesh.getUVs(name)
        counts, indices = mesh.getAssignedUVs(name)
        table.append([name, list(u), list(v), list(counts), list(indices)])
    return _digest(table)


def _read(path):
    _require(not path.isInstanced(), "Instanced meshes are unsupported.")
    mesh = om.MFnMesh(path)
    _require(not mesh.isIntermediateObject and not mesh.getHoles(),
             "Intermediate shapes and polygon faces with holes are unsupported.")
    matrix = path.inclusiveMatrix()
    _require(all(map(math.isfinite, matrix)) and not matrix.isSingular(),
             "The mesh transform must be finite and invertible.")
    points = [[p.x, p.y, p.z] for p in mesh.getPoints(om.MSpace.kWorld)]
    _require(points and all(all(map(math.isfinite, p)) for p in points),
             "Invalid evaluated mesh positions.")
    counts, ids = mesh.getVertices()
    corners = list(ids)
    faces, offset = [], 0
    for size in counts:
        faces.append(corners[offset:offset + size])
        offset += size
    _require(faces and offset == len(corners), "Missing or inconsistent face connectivity.")
    identity = dict(dag=path.fullPathName(), uuid=mesh.uuid().asString(),
                    frame=cmds.currentTime(query=True), matrix=list(matrix),
                    uv_sha256=_uv_digest(mesh))
    return dict(points=points, faces=faces, identity=identity)


def capture():
    """Read the explicit selection, ignoring soft-selection weights."""
    _main()
    selection = om.MGlobal.getActiveSelectionList()
    name, ids = None, set()
    for index in range(selection.length()):
        path, component = selection.getComponent(index)
        _require(path.node().hasFn(om.MFn.kMesh) and not component.isNull()
                 and component.apiType() == om.MFn.kMeshVertComponent,
                 "Select only mesh vertices.")
        _require(name in (None, path.fullPathName()), "Select vertices on just one mesh.")
        name = path.fullPathName()
        fn = om.MFnSingleIndexedComponent(component)
        _require(not fn.isComplete, "Select only a local region.")
        ids.update(fn.getElements())
    _require(ids, "Select mesh vertices first.")
    snapshot = _read(_shape(name))
    n = len(snapshot["points"])
    _require(len(ids) < n and min(ids) >= 0 and max(ids) < n, "Invalid local selection.")
    snapshot["allow"] = sorted(ids)
    return snapshot


def assert_current(snapshot):
    """Fail closed even on a same-count topology change, UV edit or pose change."""
    _main()
    path = _shape(snapshot["identity"]["dag"])
    live = _read(path)
    for key in ("identity", "faces", "points"):
        _require(live[key] == snapshot[key], "Source %s changed. Capture again." % key)
    return path


def _changed(snapshot, points):
    base = snapshot["points"]
    n = len(base)
    _require(len(points) == n, "Vertex count mismatch.")
    active = set(snapshot["allow"]) - set(snapshot.get("locked", ()))
    _require(active and len(active) < n and all(type(i) is int and 0 <= i < n for i in active),
             "Invalid editable region.")
    limit = snapshot.get("max_mm", 10)
    _require(type(limit) in (int, float) and 0 < limit <= 10, "Invalid displacement limit.")
    changed = set()
    for i, (p, q) in enumerate(zip(base, points)):
        _require(len(q) == 3 and all(type(x) in (int, float) and math.isfinite(x) for x in q),
                 "Invalid vertex coordinates.")
        if tuple(p) != tuple(q):
            _require(i in active, "Protected vertex changed: %d" % i)
            _require(math.dist(p, q) * 10 <= limit + 1e-9, "Displacement limit exceeded.")
            changed.add(i)
    return changed


def _match(snapshot, actual, points, changed):
    for key in ("matrix", "uv_sha256"):
        _require(actual["identity"][key] == snapshot["identity"][key],
                 "Preview %s differs from source." % key)
    _require(actual["faces"] == snapshot["faces"] and len(actual["points"]) == len(points),
             "Preview connectivity or vertex count changed.")
    for i, (p, q) in enumerate(zip(points, actual["points"])):
        if i in changed:
            _require(math.dist(p, q) <= _READBACK_CM, "Precision loss at vertex %d." % i)
        else:
            _require(tuple(p) == tuple(q), "Untouched vertex moved: %d" % i)


def _check_pair(root, child):
    """Refuse recursive deletion after reparenting, instancing or adding children."""
    _require(root.isValid() and (child is None or child.isValid()), "Preview no longer exists.")
    fn = om.MFnDagNode(root.object())
    _require(not fn.isInstanced(True) and fn.getPath().length() == 1,
             "Preview transform was instanced or reparented.")
    if child is None:
        _require(fn.childCount() == 0, "Unexpected child under preview transform.")
        return
    _require(fn.childCount() == 1 and fn.child(0) == child.object(),
             "Preview children changed. Inspect them manually.")
    dag = om.MDagPath.getAPathTo(child.object())
    _require(not dag.isInstanced() and om.MFnDagNode(child.object()).childCount() == 0,
             "Unexpected preview hierarchy.")
    return dag


def _fingerprint(dag, data):
    mesh = om.MFnMesh(dag)
    identity = dict(data["identity"])
    identity.pop("frame")  # A static copy can be discarded on a different frame.
    shape = dag.fullPathName()
    attrs, links = [], []
    for node in (shape, shape.rsplit("|", 1)[0]):
        attrs.append(sorted(cmds.listAttr(node, userDefined=True) or []))
        pairs = cmds.listConnections(node, connections=True, plugs=True) or []
        links.append(sorted(zip(pairs[::2], pairs[1::2])))
    normals = [[n.x, n.y, n.z] for n in mesh.getNormals()]
    colors = [[key, [list(c) for c in mesh.getFaceVertexColors(key)]]
              for key in mesh.getColorSetNames()]
    return _digest([identity, data["points"], data["faces"], attrs, links,
                    normals, list(mesh.getNormalIds()[1]), colors])


def _owned_mesh(path):
    _require(path in _owned, "Unknown preview. Refusing to use a name alone.")
    root, child, stamp = _owned[path]
    dag = _check_pair(root, child)
    data = _read(dag)
    _require(_fingerprint(dag, data) == stamp, "Preview changed. Inspect it manually.")
    return data


def _remove(root, child):
    _check_pair(root, child)
    modifier = om.MDagModifier()
    modifier.deleteNode(root.object())
    modifier.doIt()


def preview(snapshot, points):
    """Build a static independent target, then read back every indexed corner and point."""
    source = assert_current(snapshot)
    changed = _changed(snapshot, points)
    matrix = source.inclusiveMatrix()
    local = om.MFnMesh(source).getPoints(om.MSpace.kObject)
    inverse = matrix.inverse()
    for i in changed:
        local[i] = om.MPoint(*points[i]) * inverse

    parent = om.MFnTransform()
    root = om.MObjectHandle(parent.create())
    child = None
    try:
        parent.setName("ViSculptPreview_" + uuid.uuid4().hex[:12])
        # A frozen world matrix keeps untouched coordinates exact under rotated,
        # scaled or animated parents without copying any rig connections.
        plug = parent.findPlug("offsetParentMatrix", False)
        plug.setMObject(om.MFnMatrixData().create(matrix))
        copied = om.MFnMesh().copy(source.node(), root.object())
        _require(copied != source.node(), "Refusing to write to source geometry.")
        child = om.MObjectHandle(copied)
        dag = _check_pair(root, child)
        mesh = om.MFnMesh(dag)
        _require(not mesh.findPlug("inMesh", False).isDestination,
                 "Preview has construction history.")
        _match(snapshot, _read(dag), snapshot["points"], set())
        mesh.setPoints(local, om.MSpace.kObject)
        shading = om.MSelectionList()
        shading.add(":initialShadingGroup")
        om.MFnSet(shading.getDependNode(0)).addMember((dag, om.MObject.kNullObj))
        actual = _read(dag)
        _match(snapshot, actual, points, changed)
        assert_current(snapshot)
        path = parent.fullPathName()
        _owned[path] = (root, child, _fingerprint(dag, actual))
        return path
    except Exception:
        _remove(root, child)
        raise


def assert_preview(path, snapshot, points):
    """Before exporting, verify both the captured source and the owned target."""
    assert_current(snapshot)
    _match(snapshot, _owned_mesh(path), points, _changed(snapshot, points))


def discard(path):
    """Remove only this session's intact, independent copy. Never delete by prefix."""
    _main()
    _owned_mesh(path)
    root, child, _ = _owned[path]
    _remove(root, child)
    del _owned[path]


def release(path):
    """Forget an accepted, missing or edited copy without editing any node."""
    _main()
    _owned.pop(path, None)
