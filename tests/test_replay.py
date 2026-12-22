"""The public replay uses a deliberately narrow view of the incident journal."""

import json
from unittest.mock import Mock

from evals.export_replay import REPLAYS, archive, replay_event
from tests import OfflineTestCase


class ReplayTests(OfflineTestCase):
    def test_projection_drops_raw_text_paths_and_other_private_fields(self):
        candidate = {
            "tool": "read_config", "decision": "auto", "arguments": {},
            "result": {"ok": True, "data": {
                "config": "# AQ.fake-secret\nset $backend http://api:8001;\ninclude C:/private/user.conf;",
            }},
        }
        result = replay_event(candidate)
        self.assertIn(["API upstream", "http://api:8001"], result["details"])
        self.assertNotIn("private", json.dumps(result))
        self.assertNotIn("fake-secret", json.dumps(result))
        self.assertEqual(replay_event({"step": 1, "model_turn": {"secret": "private"}})["summary"], "Turn 1")

    def test_archive_uses_only_completed_scripted_runs_with_recorded_verdicts(self):
        store = Mock()
        store.eval_rows.return_value = [
            {"scenario_id": name, "result": {
                "status": "complete", "incident": index, "agent": {"resolved": index < 3},
            }} for index, name in enumerate(REPLAYS)
        ]
        store.steps.side_effect = lambda incident: [{"payload": {"final_health_ok": incident < 3}}]
        result = archive(store, "batch")
        store.eval_rows.assert_called_once_with("batch", "scripted")
        self.assertEqual([run["status"] for run in result["runs"]], ["Resolved"] * 3 + ["Escalated"] * 2)
        self.assertFalse(any("incident" in run for run in result["runs"]))
