"""Connectivity monitoring with sliding windows and hysteresis."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from .models import NetworkState, NetworkStatus, utc_now


@dataclass
class ConnectivityConfig:
    window_seconds: float = 30.0
    window_max_requests: int = 5
    offline_failure_threshold: int = 3
    recovery_success_threshold: int = 3
    degraded_success_threshold: int = 2
    recovery_min_interval_seconds: float = 2.0
    slow_plan_threshold_seconds: float = 20.0
    observation_ttl_seconds: float = 30.0


@dataclass
class _PlanSample:
    request_id: str
    finished_at: datetime
    success: bool
    timed_out: bool
    latency_ms: float


class ConnectivityMonitor:
    """Tracks logical planning requests separately from lightweight probes."""

    def __init__(self, config: Optional[ConnectivityConfig] = None):
        self.config = config or ConnectivityConfig()
        self.status = NetworkStatus.DEGRADED
        self._observed = False
        self._samples: deque[_PlanSample] = deque()
        self._seen_connection_events: set[str] = set()
        self._consecutive_errors = 0
        self._consecutive_successes = 0
        self._last_recovery_success: Optional[datetime] = None
        self._last_success: Optional[datetime] = None
        self._last_plan_success: Optional[datetime] = None
        self._last_error_type: Optional[str] = None
        self._last_probe_latency_ms: Optional[float] = None
        self._last_request_latency_ms: Optional[float] = None
        self._service_fault_pending = False
        self._updated_at = datetime.now(timezone.utc)

    def _trim(self, now: datetime) -> None:
        boundary = now - timedelta(seconds=self.config.window_seconds)
        while self._samples and self._samples[0].finished_at < boundary:
            self._samples.popleft()
        while len(self._samples) > self.config.window_max_requests:
            self._samples.popleft()

    def _record_connection_outcome(
        self,
        event_id: str,
        success: bool,
        source: str,
        error_type: Optional[str],
        service_healthy: bool,
        now: datetime,
    ) -> None:
        if event_id in self._seen_connection_events:
            return
        self._seen_connection_events.add(event_id)
        self._observed = True
        self._updated_at = now
        if success:
            self._consecutive_errors = 0
            interval_ok = (
                self._last_recovery_success is None
                or (now - self._last_recovery_success).total_seconds() >= self.config.recovery_min_interval_seconds
            )
            if interval_ok:
                self._consecutive_successes += 1
                self._last_recovery_success = now
            self._last_success = now
            if service_healthy:
                self._service_fault_pending = False
            if self.status == NetworkStatus.OFFLINE:
                self.status = NetworkStatus.RECOVERING
            elif self.status == NetworkStatus.RECOVERING:
                if self._consecutive_successes >= self.config.recovery_success_threshold:
                    self.status = NetworkStatus.STABLE
            elif self.status == NetworkStatus.DEGRADED:
                enough = self._consecutive_successes >= self.config.degraded_success_threshold
                if enough and (not self._service_fault_pending or service_healthy):
                    self.status = NetworkStatus.STABLE
            elif self.status == NetworkStatus.STABLE:
                self.status = NetworkStatus.STABLE
        else:
            self._consecutive_errors += 1
            self._consecutive_successes = 0
            self._last_recovery_success = None
            self._last_error_type = error_type or "connection_failure"
            if self._consecutive_errors >= self.config.offline_failure_threshold:
                self.status = NetworkStatus.OFFLINE
            elif self.status == NetworkStatus.RECOVERING:
                self.status = NetworkStatus.OFFLINE
            else:
                self.status = NetworkStatus.DEGRADED

    def record_plan_result(
        self,
        request_id: str,
        *,
        success: bool,
        latency_ms: float,
        timed_out: bool = False,
        connection_failed: bool = False,
        service_error: bool = False,
        rate_limited: bool = False,
        service_error_type: Optional[str] = None,
        finished_at: Optional[datetime] = None,
        connection_event_id: Optional[str] = None,
    ) -> NetworkState:
        now = finished_at or datetime.now(timezone.utc)
        if any(sample.request_id == request_id for sample in self._samples):
            return self.snapshot(now)
        self._samples.append(_PlanSample(request_id, now, success, timed_out, latency_ms))
        self._last_request_latency_ms = latency_ms
        self._trim(now)
        if success:
            self._last_plan_success = now
        if service_error or rate_limited or timed_out:
            self._service_fault_pending = True
            self._last_error_type = (
                "timeout" if timed_out else "rate_limited" if rate_limited
                else service_error_type or "service_error"
            )
            if self.status == NetworkStatus.STABLE:
                self.status = NetworkStatus.DEGRADED
        slow = latency_ms >= self.config.slow_plan_threshold_seconds * 1000
        if slow and self.status == NetworkStatus.STABLE:
            self.status = NetworkStatus.DEGRADED
            self._last_error_type = "slow_plan"
        # Rate limits and server errors prove reachability and are not connection failures.
        if connection_failed or success or service_error or rate_limited:
            connection_success = success or service_error or rate_limited
            self._record_connection_outcome(
                connection_event_id or f"plan:{request_id}",
                connection_success and not connection_failed,
                "plan",
                "connection_failure" if connection_failed else self._last_error_type,
                success,
                now,
            )
        else:
            # A planning timeout is a service-availability signal, not proof that
            # the underlying connection failed.
            self._observed = True
            self._updated_at = now
        return self.snapshot(now)

    def record_probe(
        self,
        probe_id: str,
        *,
        success: bool,
        latency_ms: Optional[float] = None,
        error_type: Optional[str] = None,
        observed_at: Optional[datetime] = None,
        service_healthy: bool = False,
    ) -> NetworkState:
        now = observed_at or datetime.now(timezone.utc)
        self._last_probe_latency_ms = latency_ms
        self._record_connection_outcome(
            f"probe:{probe_id}", success, "probe", error_type, service_healthy, now
        )
        return self.snapshot(now)

    def snapshot(self, now: Optional[datetime] = None) -> NetworkState:
        current = now or datetime.now(timezone.utc)
        self._trim(current)
        count = len(self._samples)
        timeout_rate = None if count == 0 else sum(x.timed_out for x in self._samples) / count
        failure_rate = None if count == 0 else sum(not x.success for x in self._samples) / count
        valid_until = self._updated_at + timedelta(seconds=self.config.observation_ttl_seconds)
        return NetworkState(
            status=self.status,
            api_reachable=None if not self._observed else self._consecutive_errors == 0,
            probe_latency_ms=self._last_probe_latency_ms,
            request_latency_ms=self._last_request_latency_ms,
            timeout_rate=timeout_rate,
            failure_rate=failure_rate,
            consecutive_errors=self._consecutive_errors,
            consecutive_successes=self._consecutive_successes,
            last_success_time=self._last_success.isoformat() if self._last_success else None,
            last_plan_success_time=self._last_plan_success.isoformat() if self._last_plan_success else None,
            last_error_type=self._last_error_type,
            sample_count=count,
            updated_at=self._updated_at.isoformat(),
            valid_until=valid_until.isoformat(),
            observation_valid=self._observed and current <= valid_until,
        )
