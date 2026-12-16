"""Pure adapter guard tests, with no fake Maya geometry implementation."""
from copy import deepcopy
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
from types import ModuleType
import unittest
from unittest.mock import patch


class GuardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / "visculpt_maya" / "host.py"
        spec = spec_from_file_location("_host_validation", path)
        cls.host = module_from_spec(spec)
        modules = {name: ModuleType(name) for name in (
            "maya", "maya.cmds", "maya.api", "maya.api.OpenMaya")}
        modules["maya"].api = modules["maya.api"]
        modules["maya"].cmds = modules["maya.cmds"]
        modules["maya.api"].OpenMaya = modules["maya.api.OpenMaya"]
        with patch.dict(sys.modules, modules):
            spec.loader.exec_module(cls.host)

    def setUp(self):
        self.snapshot = dict(points=[[0., 0., 0.], [1., 0., 0.], [0., 1., 0.]],
                             faces=[[0, 1, 2]], allow=[0, 1], locked=[1], max_mm=1,
                             identity={"matrix": list(range(16)), "uv_sha256": "UV"})
        self.copy = deepcopy(self.snapshot)
        self.copy["points"][0][2] = .05

    def test_reject_mask_and_budget_bypass(self):
        self.assertEqual(self.host._changed(self.snapshot, self.copy["points"]), {0})
        for i, distance in ((0, .11), (1, 1e-9), (2, 1e-9), (0, float("nan"))):
            points = deepcopy(self.snapshot["points"])
            points[i][2] = distance
            with self.subTest(i=i), self.assertRaises(ValueError):
                self.host._changed(self.snapshot, points)

    def test_exact_protected_readback_even_below_moved_tolerance(self):
        expected = deepcopy(self.copy["points"])
        self.copy["points"][0][2] += 1e-6
        self.host._match(self.snapshot, self.copy, expected, {0})
        self.copy["points"][1][2] += 1e-10
        with self.assertRaises(ValueError):
            self.host._match(self.snapshot, self.copy, expected, {0})

    def test_readback_rejects_reindex_uv_and_transform_changes(self):
        for key, value in (("faces", [[1, 2, 0]]), ("uv_sha256", "changed"), ("matrix", [])):
            actual = deepcopy(self.copy)
            (actual if key == "faces" else actual["identity"])[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.host._match(self.snapshot, actual, self.copy["points"], {0})
        with self.assertRaises(ValueError):
            self.host._match(self.snapshot, self.copy, self.copy["points"][::-1], {0})

    def test_release_removes_discard_permission(self):
        path = "|preview"
        self.host._owned[path] = (None, None, "test")
        self.host.release(path)
        with self.assertRaises(ValueError):
            self.host.discard(path)
