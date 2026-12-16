"""Run this script with mayapy in a fresh process, never from the GUI.

The fixture is synthetic and in-memory. No file is opened, saved or reset.
"""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


class HostSmoke(unittest.TestCase):
    def test_evaluated_target_and_stale_readback(self):
        cmds.currentUnit(linear="mm")
        group = cmds.group(empty=True, name="asset")
        body = cmds.polyPlane(name="body", subdivisionsX=4, subdivisionsY=4,
                              width=200, height=200, constructionHistory=False)[0]
        cmds.parent(body, group)
        body = "|asset|body"
        cmds.polyUVSet(body, copy=True, uvSet="map1", newUVSet="extra")
        # Same short transform and mesh names on a separate DAG path.
        other = cmds.group(empty=True, name="other")
        duplicate = cmds.duplicate(body, name="spare")[0]
        duplicate = cmds.parent(duplicate, other)[0]
        cmds.rename(duplicate, "body")
        cmds.setAttr(group + ".rotateZ", 23)
        cmds.setAttr(group + ".scaleX", 1.4)
        cmds.setAttr(group + ".translateX", 120)
        cmds.select(clear=True)
        joint = cmds.joint(name="driver")
        skin = cmds.skinCluster(joint, body, toSelectedBones=True)[0]
        cmds.setAttr(joint + ".translateY", 8)
        center = body + ".vtx[12]"
        cmds.select(center, "|other|body.vtx[0]", replace=True)
        with self.assertRaises(ValueError):
            host.capture()
        cmds.select(body + ".vtx[11:13]", replace=True)
        snap = json.loads(json.dumps(host.capture(), allow_nan=False))
        self.assertEqual(snap["allow"], [11, 12, 13])
        self.assertEqual(set(cmds.polyUVSet(body, query=True, allUVSets=True)), {"map1", "extra"})
        # The centre was translated 120 mm by its group and 8 mm by its joint.
        for pos, world_cm in zip(snap["points"][12], [12.0, 0.8, 0.0]):
            self.assertAlmostEqual(pos, world_cm, places=4)
        snap = session.prepare(snap, seeds=[12], locked=[13], max_mm=2.0)
        target, metrics = session.evaluate(
            snap, [dict(type="move", seeds=[12], radius_mm=10, delta_mm=[0, 1, 0])]
        )
        self.assertEqual(metrics["changed_vertices"], 1)
        self.assertAlmostEqual(target[12][1] - snap["points"][12][1], 0.1)
        skin_weights = cmds.skinPercent(skin, center, query=True, value=True)
        history = cmds.listHistory(body)
        for bad_id in (0, 13):
            bad = [list(xyz) for xyz in target]
            bad[bad_id][1] += 0.01
            with self.assertRaises(ValueError):
                host.preview(snap, bad)
        with self.assertRaises(ValueError):
            host.preview(snap, target[:-1])
        stale = deepcopy(snap)
        stale["faces"][0].reverse()
        with self.assertRaises(ValueError):
            host.assert_current(stale)
        stale = deepcopy(snap)
        stale["identity"]["uuid"] = "stale"
        with self.assertRaises(ValueError):
            host.assert_current(stale)

        before = set(cmds.ls(type="transform", long=True))
        with patch.object(host, "_fingerprint", side_effect=RuntimeError("injected")):
            with self.assertRaisesRegex(RuntimeError, "injected"):
                host.preview(snap, target)
        self.assertEqual(before, set(cmds.ls(type="transform", long=True)))
        copy = host.preview(snap, target)
        host.assert_preview(copy, snap, target)
        self.assertEqual(cmds.skinPercent(skin, center, query=True, value=True), skin_weights)
        self.assertEqual(cmds.listHistory(body), history)
        self.assertEqual(set(cmds.polyUVSet(copy, query=True, allUVSets=True)), {"map1", "extra"})
        cmds.select(copy + ".vtx[12]", replace=True)
        copied = host.capture()
        self.assertNotEqual(copied["identity"]["uuid"], snap["identity"]["uuid"])
        self.assertEqual(copied["identity"]["uv_sha256"], snap["identity"]["uv_sha256"])
        self.assertEqual(copied["faces"], snap["faces"])
        self.assertEqual(len(copied["points"]), len(target))
        for i, point in enumerate(copied["points"]):
            if i != 12:
                self.assertEqual(point, snap["points"][i])
            else:
                for actual, expected in zip(point, target[i]):
                    self.assertAlmostEqual(actual, expected, delta=2e-5)
        cmds.currentTime(snap["identity"]["frame"] + 1)
        with self.assertRaises(ValueError):
            host.assert_current(snap)
        cmds.currentTime(snap["identity"]["frame"])
        cmds.setAttr(joint + ".translateY", 10)
        with self.assertRaises(ValueError):
            host.assert_preview(copy, snap, target)
        self.assertEqual(host.capture()["points"], copied["points"])
        host.discard(copy)
        self.assertFalse(cmds.objExists(copy))
        cmds.setAttr(joint + ".translateY", 8)
        host.assert_current(snap)

        copy = host.preview(snap, target)
        child = cmds.createNode("transform", name="artistData", parent=copy)
        with self.assertRaises(ValueError):
            host.discard(copy)
        self.assertTrue(cmds.objExists(child))
        cmds.delete(child)
        cmds.move(0, 1, 0, copy + ".vtx[12]", relative=True, worldSpace=True)
        with self.assertRaises(ValueError):
            host.assert_preview(copy, snap, target)
        with self.assertRaises(ValueError):
            host.discard(copy)
        with self.assertRaises(ValueError):
            host.discard(body)
        self.assertTrue(cmds.objExists(copy))

        cmds.setAttr(group + ".translateX", 130)
        with self.assertRaises(ValueError):
            host.assert_current(snap)
        cmds.setAttr(group + ".translateX", 120)
        host.assert_current(snap)
        cmds.polyEditUV(body + ".map[0]", relative=True, uValue=0.1, vValue=0.0)
        with self.assertRaises(ValueError):
            host.assert_current(snap)
        cmds.instance(body, name="bodyInstance")
        cmds.select(center, replace=True)
        with self.assertRaises(ValueError):
            host.capture()


if __name__ == "__main__":
    import maya.standalone

    maya.standalone.initialize(name="python")
    try:
        import maya.cmds as cmds

        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from visculpt_maya import host, session

        result = unittest.main(argv=[sys.argv[0]], verbosity=2, exit=False)
    finally:
        maya.standalone.uninitialize()
    sys.exit(0 if result.result.wasSuccessful() else 1)
