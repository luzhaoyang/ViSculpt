"""Local-only launcher tests. No credentials or provider connections needed."""
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

from visculpt_maya import runner


class RunnerTests(unittest.TestCase):
    def _patch(self, item):
        result = item.start()
        self.addCleanup(item.stop)
        return result

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self._patch(patch.object(runner, "_ROOT", self.root))
        self.case = self.root / "测试 case"
        self.case.mkdir()
        (self.case / "case.json").touch()
        self.script = self.root / "maya" / "agent_cli.py"
        self.python = self.root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        self.audit = self.case / "agent-1.json"
        self.proposal = self.case / "candidate-1" / "proposal.json"
        for f in (self.script, self.python, self.audit, self.proposal):
            f.parent.mkdir(parents=True, exist_ok=True)
            f.touch()
        self.pending = queue.Queue()
        utils = ModuleType("maya.utils")
        utils.executeDeferred = self.pending.put
        self._patch(patch.dict("sys.modules", {"maya.utils": utils}))
        self.run = self._patch(patch.object(subprocess, "run"))
        self.callback = Mock()

    def _finish(self):
        deferred = self.pending.get(timeout=5)
        self.assertFalse(runner.busy())
        self.callback.assert_not_called()
        deferred()
        self.callback.assert_called_once()
        return self.callback.call_args.args

    def test_isolation_single_worker_and_deferred_callback(self):
        ready = threading.Event()
        stop = threading.Event()

        def simulate(*args, **kwargs):
            ready.set()
            stop.wait(5)
            return subprocess.CompletedProcess([], 0,
                "noise\nAudit: %s\nFor manual review in Maya: %s\n" % (self.audit, self.proposal))

        self.run.side_effect = simulate
        goal = '小幅提拉 "left" & stay local'
        with patch.dict(os.environ, {key: "maya" for key in (
            "PYTHONPATH", "PYTHONHOME", "LD_LIBRARY_PATH", "QT_PLUGIN_PATH", "MAYA_LOCATION", "PATH"
        )}):
            runner.start(self.case, goal, self.callback)
            try:
                self.assertTrue(ready.wait(5))
                self.assertTrue(runner.busy())
                with self.assertRaises(RuntimeError):
                    runner.start(self.case, goal, self.callback)
            finally:
                stop.set()
            ok, message = self._finish()
        self.assertTrue(ok)
        self.assertIn(str(self.proposal), message)
        self.assertNotIn("noise", message)
        args, kwargs = self.run.call_args
        self.assertEqual(args[0], [str(self.python), str(self.script), str(self.case),
                                   "--goal=" + goal, "--send-views"])
        self.assertFalse(kwargs["shell"])
        self.assertEqual(kwargs["cwd"], str(self.root))
        self.assertEqual(kwargs["encoding"], "utf-8")
        self.assertNotIn("maya", kwargs["env"].values())

    def test_timeout_hides_command(self):
        self.run.side_effect = subprocess.TimeoutExpired(["private_argument"], 1200)
        runner.start(self.case, "test", self.callback)
        ok, message = self._finish()
        self.assertFalse(ok)
        self.assertIn("timed out", message)
        self.assertNotIn("private_argument", message)

    def test_abstain_reports_only_known_status_and_audit_path(self):
        self.run.return_value = subprocess.CompletedProcess([], 1,
            "Audit: %s\nNo recommendation: abstained\n" % self.audit)
        runner.start(self.case, "test", self.callback)
        ok, message = self._finish()
        self.assertFalse(ok)
        self.assertIn("abstained", message)
        self.assertIn(str(self.audit), message)

    def test_reject_unexpected_output_and_missing_venv(self):
        bad = subprocess.CompletedProcess([], 0, "unknown output with secret")
        self.assertNotIn("secret", runner._result(self.case, bad)[1])
        self.python.unlink()
        with self.assertRaises(RuntimeError):
            runner.start(self.case, "test", self.callback)
        self.run.assert_not_called()
        self.assertFalse(runner.busy())
