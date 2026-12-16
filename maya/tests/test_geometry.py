"""Headless checks for indexed, mask-limited edits."""

from copy import deepcopy
import math
import struct
import unittest

from visculpt_maya.geometry import edit, topology_hash, validate_mesh


def grid(width=5, height=3):
    points = [(float(x), float(y), 0.0) for y in range(height) for x in range(width)]
    faces = []
    for row in range(height - 1):
        for col in range(width - 1):
            i = row * width + col
            faces.append([i, i + 1, i + 1 + width, i + width])
    return points, faces


def stroke(seed=7, delta=0.5, radius=4):
    return dict(type="move", seeds=[seed], radius_mm=radius, delta_mm=[0, 0, delta])


class FixedTopologyTest(unittest.TestCase):
    def setUp(self):
        self.points, self.faces = grid()
        self.plan = {
            "allow": [5, 6, 7, 8, 9], "locked": [8],
            "topology_sha256": topology_hash(self.points, self.faces),
            "unit": "cm", "max_mm": 2, "ops": [stroke()],
        }

    def run_edit(self, **changes):
        return edit(self.points, self.faces, {**self.plan, **changes})

    def test_hash_is_sculptagent_v01_compatible(self):
        # SHA-256 of the canonical JSON [4,[[0,1,2,3]]].
        self.assertEqual(topology_hash(self.points[:4], [(0, 1, 2, 3)]),
                         "c1dd6498b0a8fc2d474b85896c819315e8e57b9ef606ee499858bbbaa622c3fc")
        self.points[0] = (0, 0, 0.25)
        self.assertEqual(topology_hash(self.points, self.faces), self.plan["topology_sha256"])

    def test_faces_are_ordered_and_id_sensitive(self):
        face = self.faces[0]
        cases = [
            self.faces[::-1],
            [face[::-1]] + self.faces[1:],
            [face[1:] + face[:1]] + self.faces[1:],
            [[1 - i if i in (0, 1) else i for i in f] for f in self.faces],
        ]
        for faces in cases:
            with self.subTest(faces=faces), self.assertRaisesRegex(ValueError, "Topology"):
                edit(self.points, faces, self.plan)
        with self.assertRaisesRegex(ValueError, "Topology"):
            edit(self.points + [(0, 0, 0)], self.faces, self.plan)

    def test_inputs_preserved_and_excluded_or_locked_ids_are_exact(self):
        self.points[8] = (3.0, 1.0, -0.0)
        original = deepcopy((self.points, self.faces, self.plan))
        after, report = self.run_edit(ops=[stroke(radius=20)])
        self.assertEqual(original, (self.points, self.faces, self.plan))
        self.assertEqual(len(after), len(self.points))
        self.assertEqual(report["changed_vertices"], 2)
        self.assertEqual(report["protected_vertices"], 11)
        self.assertEqual(report["protected_changed"], 0)
        self.assertEqual(report["flip_or_degenerate_flags"], 0)
        self.assertGreater(report["checked_triangles"], 0)
        self.assertFalse(report["self_intersection_checked"])
        for i in range(len(after)):
            if i not in (6, 7):
                self.assertEqual(struct.pack("ddd", *after[i]), struct.pack("ddd", *self.points[i]))
        self.assertEqual(after[6], (1.0, 1.0, 0.025))
        self.assertEqual(after[7], (2.0, 1.0, 0.05))

    def test_geodesic_does_not_cross_locked_ring_or_quad_diagonals(self):
        for changes in ({"locked": [6, 8]}, {"allow": [5, 7, 9]}, {"allow": [1, 7, 13]}):
            after, _ = self.run_edit(ops=[stroke(radius=100)], **changes)
            self.assertEqual([i for i, p in enumerate(after) if p != self.points[i]], [7])

    def test_two_nearby_surfaces_share_no_weights(self):
        pts = self.points + [(x, y, 0.003) for x, y, _ in self.points]
        faces = self.faces + [[i + len(self.points) for i in f] for f in self.faces]
        plan = dict(self.plan, topology_sha256=topology_hash(pts, faces),
                    allow=[6, 7, 21, 22], ops=[stroke(delta=-0.1, radius=50)])
        after, _ = edit(pts, faces, plan)
        self.assertEqual(after[15:], pts[15:])
        self.assertNotEqual(after[6], pts[6])

    def test_units_are_explicit_and_brush_values_always_mm(self):
        for unit, scale in (("mm", 1), ("cm", 10), ("m", 1000)):
            with self.subTest(unit=unit):
                after, metrics = self.run_edit(unit=unit)
                self.assertAlmostEqual(after[7][2], 0.5 / scale)
                self.assertAlmostEqual(metrics["max_mm"], 0.5)

    def test_inflate_smooth_and_relax(self):
        inflate = dict(type="inflate", amount_mm=1, radius_mm=5, seeds=[7])
        smooth = dict(type="smooth", strength=0.4, radius_mm=5, seeds=[7])
        after, report = self.run_edit(ops=[inflate, smooth])
        self.assertAlmostEqual(after[7][2], 0.06)
        self.assertAlmostEqual(report["max_travel_mm"], 1.4)
        relaxed, _ = self.run_edit(ops=[inflate, dict(smooth, type="relax")])
        self.assertAlmostEqual(relaxed[7][2], 0.1)
        self.points[7] = (2.125, 1, 0)
        relaxed, _ = self.run_edit(ops=[dict(smooth, type="relax")])
        self.assertAlmostEqual(relaxed[7][0], 2.075)
        self.assertEqual(relaxed[7][2], 0)

    def test_budget_is_path_length_and_direction_independent(self):
        ops = [stroke(delta=1.1), stroke(delta=-1.1)]
        for steps in (ops, [dict(stroke(), delta_mm=[1.5, 1.5, 0])]):
            with self.assertRaisesRegex(ValueError, "Cumulative"):
                self.run_edit(ops=steps)
        self.assertEqual(self.points[7], (2.0, 1.0, 0.0))
        _, metrics = self.run_edit(ops=[stroke(delta=1.0), stroke(delta=-1.0)])
        self.assertEqual(metrics["changed_vertices"], 0)
        self.assertEqual(metrics["max_travel_mm"], 2.0)

    def test_rejects_degenerate_or_flipped_primary_and_alternate_triangles(self):
        # Positive areas for both triangles of the primary diagonal still
        # permit a corner to cross the other diagonal of a quad.
        points = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
        for face, delta in (([0, 1, 2], [1, 0, 0]), ([0, 1, 2], [1.2, 0, 0]),
                            ([0, 1, 2, 3], [0.6, 0.6, 0])):
            plan = dict(self.plan, unit="mm", allow=[0], locked=[],
                        topology_sha256=topology_hash(points, [face]),
                        ops=[dict(stroke(0), delta_mm=delta)])
            with self.subTest(face=face, delta=delta), self.assertRaisesRegex(ValueError, "triangle"):
                edit(points, [face], plan)

    def test_invalid_mesh_fails_before_any_brush(self):
        for face in ([0, 1, 2], [0, 1], [0, 1, 5, 8, 9], [0, 1, 1],
                     [0, 1, True], [0, 1, 15], [-1, 0, 6], [0, 1, 6.0]):
            with self.subTest(face=face), self.assertRaises(ValueError):
                validate_mesh(self.points, [face])
        for point in ((0, 1), (0, 0, math.inf), (0, math.nan, 1), (True, 1, 0)):
            with self.subTest(point=point), self.assertRaises(ValueError):
                validate_mesh([point] + self.points[1:], self.faces)
        with self.assertRaises(ValueError):
            validate_mesh([], [])

    def test_plan_schema_and_mask_rejections(self):
        for patch in (
            {"allow": [7, 7]}, {"allow": [7, True]}, {"locked": [8, 8]},
            {"allow": [7.0]}, {"locked": [-1]}, {"locked": [7]},
            {"allow": [15]}, {"allow": []}, {"locked": [5, 6, 7, 8, 9]},
            {"max_mm": math.nan}, {"max_mm": 11}, {"max_mm": False},
            {"unit": "in"}, {"unit": {}}, {"ops": []}, {"ops": [stroke()] * 33},
            {"extra": None}, {"topology_sha256": None},
        ):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                self.run_edit(**patch)
        del self.plan["topology_sha256"]
        with self.assertRaises(ValueError):
            self.run_edit()

    def test_operation_schema_rejections(self):
        for bad in (None, {}, {"type": []}, dict(stroke(), type="remesh"),
                    dict(stroke(), script="foo"), dict(stroke(), radius_mm=0),
                    dict(stroke(), radius_mm=math.inf), dict(stroke(), radius_mm=True),
                    dict(stroke(), seeds=[]), dict(stroke(), seeds=[1]),
                    dict(stroke(), seeds=[7, 7]), dict(stroke(), seeds=[7, 8]),
                    dict(stroke(), seeds=[False]), dict(stroke(), delta_mm=[0, 1]),
                    stroke(delta=math.nan), stroke(delta=True),
                    dict(type="smooth", seeds=[7], radius_mm=1, strength=1.1)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.run_edit(ops=[bad])


if __name__ == "__main__":
    unittest.main()
