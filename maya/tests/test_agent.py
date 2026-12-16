"""Exercise real case serialization, rendering and validation with a fake VLM."""

from contextlib import redirect_stderr
from functools import partial
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from visculpt_maya import agent, session, views


def plan(mm=0.5):
    return dict(status="propose", reason="Round the visible patch.",
                steps=[dict(type="inflate", radius_mm=12, values=[mm])])


class AgentTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.case = Path(temp.name).resolve() / "private-case"
        # Use a small real renderer to keep this test inexpensive.
        render = patch.object(views, "render", partial(views.render, size=56))
        render.start()
        self.addCleanup(render.stop)
        capture = dict(points=[[x, y, 0] for y in range(3) for x in range(3)],
                       faces=[[i, i+1, i+4, i+3] for i in (0, 1, 3, 4)],
                       identity={"dag": "|secret|body", "uuid": "private-id"},
                       allow=[1, 3, 4, 5, 7])
        self.base = session.prepare(capture, [4], max_mm=1, region="elbow")
        session.save_case(self.case, self.base)
        self.ask = Mock()
        provider = patch.object(agent, "_provider", return_value=self.ask)
        self.provider = provider.start()
        self.addCleanup(provider.stop)

    def execute(self, *answers, attempts=2):
        self.ask.side_effect = answers
        return agent.run(self.case, "round", send_views=True, attempts=attempts)

    def test_no_network_by_default(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            agent.main([str(self.case), "--goal", "round"])
        self.assertEqual(error.exception.code, 2)
        for invalid in (0, 4, True):
            with self.assertRaises(ValueError):
                self.execute(attempts=invalid)
        self.provider.assert_not_called()

    def test_retry_is_fresh_and_review_only(self):
        retry = dict(status="retry", reason="Reduce the bump.")
        accept = dict(status="recommend", reason="Transition improved.")
        path, result = self.execute(plan(), retry, plan(.2), accept)
        self.assertEqual(session.read_json(path), result)
        self.assertEqual(result["status"], "needs_human_review")
        self.assertTrue(result["manual_approval_required"])
        self.assertEqual(session.load_case(self.case), self.base)
        proposal = self.case / result["recommendation"]
        ops = session.read_ops(self.base, proposal)
        self.assertEqual(ops, [dict(type="inflate", radius_mm=12, seeds=[4], amount_mm=.2)])
        report = session.read_json(proposal.parent / "report.json")
        self.assertAlmostEqual(report["max_mm"], .2)  # not cumulative .7
        self.assertEqual(report["protected_changed"], 0)
        requests = [c.args for c in self.ask.call_args_list]
        self.assertEqual([r[0] for r in requests],
                         ["translator", "grader", "retry_planner", "grader"])
        self.assertEqual(requests[2][2], self.case / "views.png")
        self.assertEqual(requests[2][1]["critique"], retry["reason"])
        self.assertEqual(requests[3][2], proposal.parent / "views.png")
        for _, data, image in requests:
            self.assertEqual(image.name, "views.png")
            self.assertTrue(image.read_bytes().startswith(b"\x89PNG"))
            self.assertLessEqual(set(data),
                                 {"goal", "region", "max_mm", "steps", "previous", "critique"})
            for field in ("secret", "private-", "points", "faces", "seeds", "locked", "uuid"):
                self.assertNotIn(field, json.dumps(data))

    def test_reject_model_overrides_and_invalid_values(self):
        for fields in ({"seeds": [1]}, {"locked": []}, {"type": "remesh"},
                       {"radius_mm": True}, {"radius_mm": 201}, {"values": [True]},
                       {"values": [float("nan")]}, {"values": [2]}, {"type": "move"}):
            reply = plan()
            reply["steps"][0].update(fields)
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.execute(reply)
        with self.assertRaises(ValueError):
            self.execute(dict(plan(), max_mm=999))
        self.assertFalse(list(self.case.glob("candidate-*")))

    def test_geometry_rejection_is_local_and_bounded(self):
        too_far = plan(.8)
        too_far["steps"] *= 2
        _, result = self.execute(too_far, too_far)
        self.assertEqual(result["status"], "exhausted")
        self.assertIsNone(result["recommendation"])
        self.assertEqual(self.ask.call_count, 2)
        reason = result["attempts"][0]["local_rejection"]
        self.assertNotIn(reason, json.dumps(self.ask.call_args.args[1]))
        self.assertFalse(list(self.case.glob("candidate-*")))

    def test_insufficient_evidence(self):
        abstain = dict(status="abstain", reason="Anchor is hidden.")
        _, outcome = self.execute(dict(abstain, steps=[]))
        self.assertEqual(outcome["status"], "abstained")
        self.assertFalse(list(self.case.glob("candidate-*")))
        _, outcome = self.execute(plan(), abstain)
        self.assertEqual(outcome["status"], "abstained")
        self.assertIsNone(outcome["recommendation"])

    def test_changed_baseline_never_sent(self):
        (self.case / "views.png").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.execute(plan())
        self.ask.assert_not_called()
