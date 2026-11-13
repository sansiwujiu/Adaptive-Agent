import unittest
from datetime import datetime, timedelta, timezone

from adaptive.connectivity import ConnectivityConfig, ConnectivityMonitor
from adaptive.models import NetworkStatus


class ConnectivityMonitorTest(unittest.TestCase):
    def setUp(self):
        self.monitor = ConnectivityMonitor(
            ConnectivityConfig(recovery_min_interval_seconds=1, observation_ttl_seconds=30)
        )
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def test_three_independent_connection_failures_mark_offline(self):
        for index in range(3):
            state = self.monitor.record_probe(
                str(index), success=False, observed_at=self.now + timedelta(seconds=index)
            )
        self.assertEqual(state.status, NetworkStatus.OFFLINE)
        self.assertEqual(state.consecutive_errors, 3)

    def test_recovery_requires_three_spaced_successes(self):
        for index in range(3):
            self.monitor.record_probe(
                f"f{index}", success=False, observed_at=self.now + timedelta(seconds=index)
            )
        for index in range(3):
            state = self.monitor.record_probe(
                f"s{index}", success=True, observed_at=self.now + timedelta(seconds=4 + index)
            )
        self.assertEqual(state.status, NetworkStatus.STABLE)

    def test_planning_timeout_does_not_count_as_connection_failure(self):
        state = self.monitor.record_plan_result(
            "request-1", success=False, timed_out=True, latency_ms=60000, finished_at=self.now
        )
        self.assertEqual(state.status, NetworkStatus.DEGRADED)
        self.assertEqual(state.consecutive_errors, 0)
        self.assertEqual(state.timeout_rate, 1.0)


if __name__ == "__main__":
    unittest.main()
