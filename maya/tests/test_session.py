"""Exercise the Maya boundary without importing any host code."""
from copy import deepcopy
from functools import partial
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from visculpt_maya import regions, session, views


def capture():
    return dict(points=[[float(x), float(y), 0.] for y in range(5) for x in range(5)],
                faces=[[i, i + 1, i + 6, i + 5] for i in range(20) if (i % 5) != 4],
                allow=list(range(1, 24)), identity=dict(uuid="fixture", frame=12,
                    dag="|test|bodyShape", matrix=list(range(16)), uv_sha256="testUV"))


class SessionTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "body"
        self.data = session.prepare(capture(), [12], [13], 1, "elbow")
        self.ops = [dict(type="move", seeds=[12], radius_mm=22, delta_mm=[0., 0., .5])]
        self.file = self.root.parent / "proposal.json"
        render = patch.object(views, "render", partial(views.render, size=52))
        render.start()
        self.addCleanup(render.stop)

    def test_auto_locks_and_exact_protected_positions(self):
        old = deepcopy(self.data)
        result, report = session.evaluate(self.data, self.ops)
        self.assertEqual(self.data, old)
        self.assertEqual(len(old["locked"]), 17)
        for i in old["locked"]:
            self.assertEqual(result[i], tuple(old["points"][i]))
        self.assertEqual(report["protected_changed"], 0)
        self.assertEqual(result[12][-1], .05)
        self.assertFalse(report["self_intersection_checked"])

    def test_scope_edit_rejected(self):
        for key, changed in (("allow", [12]), ("locked", []), ("max_mm", 9),
                             ("seeds", [13]), ("region", "leg"), ("unit", "mm")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                session.evaluate(dict(self.data, **{key: changed}), self.ops)

    def test_seed_authority_and_empty_result(self):
        for change in (dict(seeds=[11]), dict(seeds=[True]), dict(delta_mm=[0, 0, 0]),
                       dict(seeds=[12, 12]), dict(allow=[12])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                session.evaluate(self.data, [dict(self.ops[0], **change)])

    def test_cross_frame_swap_and_non_bound_plan(self):
        session.save_json(self.file, session.proposal(self.data, self.ops))
        changed = capture()
        changed["identity"]["frame"] += 1
        other = session.prepare(changed, [12], [13], 1, "elbow")
        self.assertEqual(self.data["topology_sha256"], other["topology_sha256"])
        with self.assertRaises(ValueError):
            session.read_ops(other, self.file)
        for record in (session.plan_for(self.data, self.ops),
                       dict(session.proposal(self.data, self.ops), locked=[])):
            self.file.write_text(json.dumps(record), encoding="utf8")
            with self.assertRaises(ValueError):
                session.read_ops(self.data, self.file)

    def test_nonfinite_and_duplicate_json(self):
        for value in ('{"ops": [], "ops": []}', '{"value": NaN}', '{"value": 1e400}'):
            self.file.write_text(value, encoding="utf-8")
            with self.assertRaises(ValueError):
                session.read_json(self.file)

    def test_border_invalid_seed_and_all_mesh(self):
        for allow, seed in (([0, 1], [0]), (list(range(25)), [12]), ([11], [12])):
            with self.subTest(seed=seed), self.assertRaises(ValueError):
                session.prepare(dict(capture(), allow=allow), seed)

    def test_inconsistent_marks_across_frames_or_point_order(self):
        base = capture()
        center = dict(capture(), allow=[12])
        locks = dict(capture(), allow=[13])
        result = regions.from_marks(base, center, locks, 1, "elbow", "LOD0")
        self.assertEqual(result, self.data)
        center["points"][11], center["points"][12] = center["points"][12], center["points"][11]
        with self.assertRaises(ValueError):
            regions.from_marks(base, center, locks, 1, "elbow", "LOD0")

    def test_region_across_frames_and_rejections(self):
        profile = regions.profile(self.data)
        current = capture()
        current["identity"]["frame"] = 16
        current["points"][11][2] = .1
        sample = regions.reuse(current, profile, "LOD0", .8)
        self.assertEqual(sample["points"], current["points"])
        self.assertNotEqual(sample["case_sha256"], self.data["case_sha256"])
        self.assertEqual(sample["max_mm"], .8)
        for key in ("dag", "uuid", "uv_sha256", "topology_sha256", "lod"):
            incorrect = deepcopy(profile)
            incorrect["key"][key] = "other"
            with self.subTest(key=key), self.assertRaises(ValueError):
                regions.reuse(current, incorrect, "LOD0", .8)

    def test_immutable_export_and_sparse_delta(self):
        session.save_case(self.root, self.data)
        with self.assertRaises(FileExistsError):
            session.save_case(self.root, self.data)
        first = session.write_candidate(self.root, self.data, self.ops)
        second = session.write_candidate(self.root, self.data, self.ops)
        self.assertNotEqual(first, second)
        for name in ("proposal.json", "plan.json", "report.json", "delta.json",
                     "preview.obj", "views.png"):
            self.assertEqual((first / name).read_bytes(), (second / name).read_bytes())
        delta = session.read_json(first / "delta.json")
        self.assertEqual(delta["space"], "evaluated_world")
        points, report = session.evaluate(self.data, self.ops)
        self.assertEqual(len(delta["rows"]), report["changed_vertices"])
        for i, x, y, z in delta["rows"]:
            p = self.data["points"][i]
            q = [a + b / 10 for a, b in zip(p, (x, y, z))]
            self.assertLess(math.dist(q, points[i]), 1e-12)
        (self.root / "input.obj").write_bytes(b"damaged")
        with self.assertRaises(ValueError):
            session.write_candidate(self.root, self.data, self.ops)
