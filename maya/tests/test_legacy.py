"""Offline migration tests using a tiny generated v/f mesh and synthetic scope."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import sculpt_cli
from visculpt_maya import session
from visculpt_maya.geometry import topology_hash


class LegacyMigrationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.source = root / "input.obj"
        self.source.write_bytes(b"# test\nv 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\nf 1 2 3 4\n")
        self.plan_path = root / "plan.json"
        self.snapshot_path = root / "snapshot.json"
        self.dest = root / "new case"
        self.plan = dict(unit="cm", allow=[0, 1, 2], locked=[1], max_mm=1,
                         ops=[dict(type="inflate", seeds=[0], amount_mm=0.5, radius_mm=5)])
        self.signature = topology_hash([None]*4, [[0, 1, 2, 3]])
        self.meta = dict(self.plan, ops=[], seeds=[0], topology_sha256=self.signature,
                         sha256=hashlib.sha256(self.source.read_bytes()).hexdigest())
        session.save_json(self.snapshot_path, self.meta)
        session.save_json(self.plan_path, self.plan)

    def run_case(self, **kwargs):
        return sculpt_cli.migrate(self.source, self.plan_path, self.dest, **kwargs)

    def test_cli_converts_vf_order_and_rejects_overwrite(self):
        result = subprocess.run([sys.executable, sculpt_cli.__file__, self.source,
                                 self.plan_path, self.dest, "--topology-sha256", self.signature],
                                text=True, capture_output=True, check=True)
        candidate = Path(result.stdout.strip())
        self.assertEqual(candidate.parent, self.dest)
        self.assertTrue((self.dest / "input.obj").is_file())
        self.assertTrue((candidate / "views.png").is_file())
        self.assertEqual(session.load_case(self.dest)["faces"], [[0, 1, 2, 3]])
        self.assertEqual(session.read_json(candidate / "delta.json")["rows"], [[0, 0, 0, 0.5]])
        with self.assertRaises(FileExistsError):
            self.run_case(topology_sha256=self.signature)

    def test_snapshot_can_supply_hash_and_scopes_seeds(self):
        candidate = self.run_case(snapshot=self.snapshot_path)
        case = session.load_case(self.dest)
        self.assertEqual(session.read_ops(case, candidate / "proposal.json"), self.plan["ops"])
        self.assertEqual(case["seeds"], [0])
        self.assertEqual(case["locked"], [1])
        self.assertFalse(case["protect_border"])

    def test_no_implicit_hash_and_no_conflicting_anchors(self):
        with self.assertRaisesRegex(ValueError, "Missing topology"):
            self.run_case()
        with self.assertRaisesRegex(ValueError, "Topology mismatch"):
            self.run_case(snapshot=self.snapshot_path, topology_sha256="x")
        self.plan_path.write_text(json.dumps(dict(self.plan, topology_sha256=None)), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "Topology mismatch"):
            self.run_case(topology_sha256=self.signature)
        self.assertFalse(self.dest.exists())

    def test_snapshot_protects_original_coordinates_and_masks(self):
        changes = [dict(allow=[0, 2]), dict(locked=[]), dict(max_mm=2),
                   dict(ops=[dict(self.plan["ops"][0], seeds=[2])])]
        for change in changes:
            self.plan_path.write_text(json.dumps(dict(self.plan, **change)), encoding="utf8")
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.run_case(snapshot=self.snapshot_path)
        self.source.write_bytes(self.source.read_bytes().replace(b"v 0 0 0", b"v 0 0 1"))
        with self.assertRaisesRegex(ValueError, "OBJ bytes"):
            self.run_case(snapshot=self.snapshot_path)
        self.assertFalse(self.dest.exists())

    def test_rejects_malformed_obj_and_unknown_operations_before_writes(self):
        original = self.source.read_bytes()
        for bad in (b"vn 0 0 1", b"f -1 2 3", b"f 1/1 2 3", b"f 1 2 5", b"v inf 1 0"):
            self.source.write_bytes(original + bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.run_case(topology_sha256=self.signature)
        self.source.write_bytes(original)
        self.plan["ops"][0]["type"] = "remesh"
        self.plan_path.write_text(json.dumps(dict(self.plan, topology_sha256=self.signature)),
                                  encoding="utf8")
        with self.assertRaises(ValueError):
            self.run_case()
        self.assertFalse(self.dest.exists())
