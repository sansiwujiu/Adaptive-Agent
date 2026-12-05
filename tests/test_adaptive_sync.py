import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from adaptive.models import CloudPlan, Controller, OrchestratorState, PlanStep, RiskLevel, TaskState
from adaptive.orchestrator import AdaptiveOrchestrator
from adaptive.storage import SQLiteStateStore
from adaptive.sync import ContextPackager, HttpCloudSyncClient, InMemorySyncClient
from adaptive.sync_auth import get_sync_api_key
from adaptive.sync_server import SyncRepository
from adaptive.whitelist import TaskWhitelist


class AdaptiveSyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        whitelist_path = root / "whitelist.yaml"
        whitelist_path.write_text("version: 1\ntasks: []\n", encoding="utf-8")
        self.store = SQLiteStateStore(root / "state.sqlite3")
        self.orchestrator = AdaptiveOrchestrator(self.store, TaskWhitelist(whitelist_path))
        self.task = TaskState.new("Open Settings")
        self.store.create_task(self.task)
        self.store.transition(self.task, "TEST_EVENT", {"value": 1})

    def tearDown(self):
        self.tmp.cleanup()

    def test_incremental_package_starts_after_cloud_ack(self):
        _, package = ContextPackager(self.store).build(self.task)
        self.assertEqual(package.event_range, (1, 1))
        self.assertEqual(len(package.events), 1)

    def test_sync_key_prefers_new_name_and_accepts_legacy_and_custom_names(self):
        with patch.dict(os.environ, {"ECOAGENT_SYNC_API_KEY": "old-key"}, clear=True):
            self.assertEqual(get_sync_api_key(), "old-key")
            os.environ["ADAPTIVE_AGENT_SYNC_API_KEY"] = "new-key"
            self.assertEqual(get_sync_api_key("ECOAGENT_SYNC_API_KEY"), "new-key")
            os.environ["CUSTOM_SYNC_KEY"] = "custom-key"
            self.assertEqual(get_sync_api_key("CUSTOM_SYNC_KEY"), "custom-key")
            self.assertIsNone(get_sync_api_key(None))

    def test_sensitive_key_variables_are_redacted(self):
        self.task.key_variables = {"app_name": "Mail", "password": "do-not-upload"}
        _, package = ContextPackager(self.store).build(self.task)
        self.assertEqual(package.task_snapshot["key_variables"]["app_name"], "Mail")
        self.assertNotIn("do-not-upload", str(package.task_snapshot))
        self.assertTrue(package.task_snapshot["key_variables"]["password"]["redacted"])

    def test_sync_ack_updates_ack_version_but_leaves_new_sync_event_pending(self):
        self.task.active_action_id = None
        self.orchestrator.begin_sync(self.task)
        _, ack = self.orchestrator.synchronize(self.task, InMemorySyncClient())
        self.assertGreaterEqual(self.task.state_version, ack.accepted_state_version)
        self.assertEqual(self.task.sync_status, "ACKED")

    def test_sync_plan_uses_accepted_snapshot_version(self):
        self.orchestrator.begin_sync(self.task)
        _, ack = self.orchestrator.synchronize(self.task, InMemorySyncClient())
        plan = CloudPlan(
            plan_id="new-plan",
            plan_version=1,
            task_id=self.task.task_id,
            request_id="request-1",
            based_on_state_version=ack.accepted_state_version,
            controller_epoch=self.task.controller_epoch,
            steps=[PlanStep("s1", "Open Settings", "visible", [], True, RiskLevel.LOW)],
        )
        valid, reason = self.orchestrator.validate_sync_plan(
            self.task, plan, "request-1", first_step_preconditions_met=True
        )
        self.assertTrue(valid, reason)

    def test_http_client_parses_complete_ack(self):
        class Response:
            def raise_for_status(self):
                return None

            def json(self):
                return {
                    "accepted_state_version": 1,
                    "accepted_event_ids": ["event-1"],
                    "conflicts": [],
                    "replan_required": True,
                    "plan": None,
                }

        class Session:
            def __init__(self):
                self.request = None

            def post(self, url, **kwargs):
                self.request = (url, kwargs)
                return Response()

        _, package = ContextPackager(self.store).build(self.task)
        package.events[0]["event_id"] = "event-1"
        session = Session()
        ack = HttpCloudSyncClient(
            "http://sync.test/v1/sync",
            api_key="secret",
            session=session,
            sleep_fn=lambda _: None,
        ).synchronize(package)
        self.assertEqual(ack.accepted_state_version, 1)
        self.assertEqual(ack.accepted_event_ids, ["event-1"])
        self.assertEqual(session.request[1]["headers"]["Authorization"], "Bearer secret")

    def test_sync_repository_is_idempotent(self):
        repository = SyncRepository(Path(self.tmp.name) / "cloud.sqlite3")
        _, package = ContextPackager(self.store).build(self.task)
        from dataclasses import asdict

        payload = asdict(package)
        first = repository.accept(payload)
        self.assertEqual(repository.accept(payload), first)
        # A fresh batch starts after the acknowledged range and uses a new ID.
        payload["batch_id"] = "next-batch"
        payload["cloud_ack_state_version"] = first["accepted_state_version"]
        payload["events"] = []
        payload["event_range"] = [first["accepted_state_version"] + 1, first["accepted_state_version"]]
        second = repository.accept(payload)
        self.assertEqual(second["accepted_state_version"], first["accepted_state_version"])
        self.assertEqual(second["conflicts"], [])


if __name__ == "__main__":
    unittest.main()
