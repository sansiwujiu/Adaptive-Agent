import tempfile
import unittest
from pathlib import Path

from adaptive.models import ActionRecord, ActionStatus, RiskLevel, TaskState
from adaptive.storage import SQLiteStateStore


class SQLiteStateStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SQLiteStateStore(Path(self.tmp.name) / "state.sqlite3")
        self.task = TaskState.new("Send a message")
        self.store.create_task(self.task)

    def tearDown(self):
        self.tmp.cleanup()

    def _record(self):
        return ActionRecord(
            action_id="action-1",
            task_id=self.task.task_id,
            step_id=None,
            plan_id="plan-1",
            plan_version=1,
            controller_epoch=0,
            based_on_state_version=self.task.state_version,
            risk_level=RiskLevel.HIGH,
            ledger_required=True,
            action_type="SEND_MESSAGE",
            target_ref="CONTACT_1",
            parameter_summary="text length: 4",
            parameter_hash="hash",
            semantic_key="semantic",
        )

    def test_ledger_transitions_increment_state_version(self):
        self.store.create_action_record(self.task, self._record())
        self.assertEqual(self.task.state_version, 1)
        self.store.transition_action(self.task, "action-1", ActionStatus.ISSUED)
        self.store.transition_action(self.task, "action-1", ActionStatus.UNKNOWN)
        self.assertEqual(self.task.state_version, 3)
        self.assertEqual(self.store.get_action_record("action-1").status, ActionStatus.UNKNOWN)

    def test_invalid_ledger_transition_is_rejected(self):
        self.store.create_action_record(self.task, self._record())
        with self.assertRaises(ValueError):
            self.store.transition_action(self.task, "action-1", ActionStatus.CONFIRMED)

    def test_action_trace_does_not_increment_semantic_version(self):
        self.store.append_action_trace(self.task.task_id, None, {"action_type": "TAP"})
        self.assertEqual(self.task.state_version, 0)


if __name__ == "__main__":
    unittest.main()
