"""Adaptive-Agent's device execution loop."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable, Optional
from uuid import uuid4

import requests

from agent.device import DeviceAgent, capture_and_encode
from config import ConfigLoader
from rpc_runtime.async_client import AsyncRPCClient
from rpc_runtime.protocol import RPCMethodError

from .adapters import DeviceExecutorAdapter, DeviceObserverAdapter
from .connectivity import ConnectivityConfig, ConnectivityMonitor
from .execution import ActionCoordinator, EscalationDetector, repeated_action_block_reason
from .fault_injection import FaultSchedule, UiPerturbationSchedule
from .models import (
    ActionResult,
    Controller,
    FailureKind,
    NetworkStatus,
    OrchestratorState,
    RiskLevel,
    StepStatus,
    SafetyDecisionType,
    StepProgress,
    TaskProgress,
    TaskState,
)
from .planners import CloudPlannerClient, PlanningFailure
from .orchestrator import AdaptiveOrchestrator
from .rpc_planner import RPCCloudPlannerClient
from .runtime import AdaptiveRuntime
from .safety import SafetyManager
from .sync import HttpCloudSyncClient, InMemorySyncClient, RPCCloudSyncClient
from .sync_auth import get_sync_api_key
from .goal_facts import (
    confirmed_facts,
    mark_all_officially_achieved,
    update_goal_facts,
)


def _connectivity_config(config: dict[str, Any]) -> ConnectivityConfig:
    known = ConnectivityConfig.__dataclass_fields__
    return ConnectivityConfig(**{key: value for key, value in config.items() if key in known})


def _capture() -> tuple[str, str]:
    directory = Path("data/screens")
    directory.mkdir(parents=True, exist_ok=True)
    path = (directory / f"{uuid4()}.png").resolve()
    return capture_and_encode(local_image_path=str(path)), str(path)


def _ui_observable(description: Optional[str]) -> bool:
    if not description:
        return False
    lowered = description.lower()
    return not lowered.startswith("observer request error") and not lowered.startswith(
        "observer response error"
    )


def _ui_hierarchy_matches(xml_text: str, criteria: dict[str, Any]) -> tuple[bool, list[str]]:
    try:
        root = ET.fromstring(xml_text[xml_text.find("<?xml"):])
    except (ET.ParseError, ValueError):
        return False, ["UI hierarchy XML is unavailable or invalid"]
    nodes = list(root.iter("node"))
    missing: list[str] = []
    package = criteria.get("package")
    if package and not any(node.attrib.get("package") == package for node in nodes):
        missing.append(f"package={package}")
    toolbar_desc = criteria.get("toolbar_content_desc")
    if toolbar_desc and not any(
        node.attrib.get("resource-id", "").endswith(":id/collapsing_toolbar")
        and node.attrib.get("content-desc") == toolbar_desc
        for node in nodes
    ):
        missing.append(f"toolbar_content_desc={toolbar_desc}")
    return not missing, missing


def _device_completion_evidence(criteria: dict[str, Any]) -> tuple[bool, list[str]]:
    serial = os.environ.get("ANDROID_SERIAL")
    prefix = ["adb"] + (["-s", serial] if serial else [])
    remote_path = f"/sdcard/adaptive_agent_completion_{uuid4().hex}.xml"
    dumped = subprocess.run(
        [*prefix, "shell", "uiautomator", "dump", remote_path],
        capture_output=True,
        text=True,
        check=False,
    )
    if dumped.returncode != 0:
        return False, [f"uiautomator dump failed with code {dumped.returncode}"]
    fetched = subprocess.run(
        [*prefix, "shell", "cat", remote_path],
        capture_output=True,
        text=True,
        check=False,
    )
    subprocess.run(
        [*prefix, "shell", "rm", remote_path],
        capture_output=True,
        text=True,
        check=False,
    )
    if fetched.returncode != 0:
        return False, [f"UI hierarchy read failed with code {fetched.returncode}"]
    return _ui_hierarchy_matches(fetched.stdout, criteria)


def _normalize_completion_evidence(value: Any) -> str:
    """Normalize punctuation without weakening deterministic phrase matching."""
    text = unicodedata.normalize("NFKC", str(value)).casefold()
    without_punctuation = "".join(
        " " if unicodedata.category(character).startswith("P") else character
        for character in text
    )
    return " ".join(without_punctuation.split())


async def _probe_cloud(
    monitor: ConnectivityMonitor,
    planner: CloudPlannerClient | RPCCloudPlannerClient,
    *,
    injected_failure: bool = False,
) -> None:
    probe_id = f"probe-{time.time_ns()}"
    started = time.monotonic()
    if injected_failure:
        monitor.record_probe(
            probe_id,
            success=False,
            latency_ms=0.0,
            error_type="InjectedPlannerOutage",
        )
        return
    try:
        if isinstance(planner, RPCCloudPlannerClient):
            try:
                await planner.probe()
                error = None
            except RPCMethodError as exc:
                # Even a rejected RPC proves the peer responded.
                error = exc.code
            reachable = True
        else:
            headers = {"Authorization": f"Bearer {planner.api_key}"} if planner.api_key else {}
            response = await asyncio.to_thread(requests.get, planner.api_url, headers=headers, timeout=5)
            # 404/405 still prove that the configured service host is reachable.
            reachable = response.status_code < 500
            error = None if reachable else f"http_{response.status_code}"
        monitor.record_probe(
            probe_id,
            success=reachable,
            latency_ms=(time.monotonic() - started) * 1000,
            error_type=error,
            service_healthy=False,
        )
    except (OSError, asyncio.IncompleteReadError, RuntimeError, ValueError) as exc:
        monitor.record_probe(
            probe_id,
            success=False,
            latency_ms=(time.monotonic() - started) * 1000,
            error_type=type(exc).__name__,
        )


async def _request_cloud_plan(
    planner: CloudPlannerClient | RPCCloudPlannerClient,
    monitor: ConnectivityMonitor,
    task: TaskState,
    *,
    injected_failure: bool = False,
) -> tuple[Optional[str], Optional[Any], bool]:
    started = time.monotonic()
    if injected_failure:
        logical_id = f"injected-{time.time_ns()}"
        monitor.record_plan_result(
            logical_id,
            success=False,
            connection_failed=True,
            latency_ms=0.0,
        )
        print("Cloud planning unavailable: injected planner outage")
        return None, None, False
    try:
        context = {
            "latest_screenshot_ref": task.screenshot_ref,
            "recent_descriptions": task.recent_descriptions[-3:],
            "current_plan_id": task.plan_id,
            "confirmed_facts": confirmed_facts(task),
            "remaining_goal_keys": list(task.remaining_goal_keys),
            "current_ui_semantics": task.ui_semantics,
            "failed_step": task.failure_history[-1].get("step", "") if task.failure_history else "",
            "recent_attempts": [
                {
                    "action_type": item.action_type,
                    "parameters": item.parameters,
                    "before_ui_summary": item.before_ui_summary,
                    "after_ui_summary": item.after_ui_summary,
                    "step_progress": item.step_progress,
                    "ui_changed": item.ui_changed,
                    "evidence": item.evidence,
                }
                for item in task.current_step_attempts[-3:]
            ],
            "failure_reason": task.invalidation_reason or "",
            "completed_semantic_steps": list(task.completed_semantic_steps),
        }
        if isinstance(planner, RPCCloudPlannerClient):
            request_id, plan = await AdaptiveOrchestrator.await_cloud_plan(
                planner.request_plan(task, context),
                probe=lambda: _probe_cloud(monitor, planner),
                interval=max(0.1, monitor.config.recovery_min_interval_seconds),
            )
        else:
            request_id, plan = await asyncio.to_thread(planner.request_plan, task, context)
        monitor.record_plan_result(
            request_id,
            success=True,
            latency_ms=(time.monotonic() - started) * 1000,
        )
        return request_id, plan, True
    except Exception as exc:
        kind = (
            exc.kind
            if isinstance(exc, PlanningFailure)
            else FailureKind.EXECUTOR_ERROR
        )
        task.last_failure_kind = kind.value
        logical_id = f"failed-{time.time_ns()}"
        connection_failed = kind == FailureKind.NETWORK_CONNECTION_ERROR
        timed_out = kind == FailureKind.NETWORK_TIMEOUT
        service_error = kind in {
            FailureKind.CLOUD_SERVICE_ERROR,
            FailureKind.CLOUD_OVERLOADED,
            FailureKind.CLOUD_REQUEST_REJECTED,
            FailureKind.PLAN_RESPONSE_INVALID,
            FailureKind.PLAN_SCHEMA_INVALID,
        }
        rate_limited = kind == FailureKind.RATE_LIMITED
        monitor.record_plan_result(
            logical_id,
            success=False,
            timed_out=timed_out,
            connection_failed=connection_failed,
            service_error=service_error,
            rate_limited=rate_limited,
            service_error_type=kind.value if service_error else None,
            latency_ms=(time.monotonic() - started) * 1000,
        )
        runtime_message = f"Cloud planning failed [{kind.value}]: {exc}"
        print(runtime_message)
        # Invalid output, schema errors, rate limits, server errors and a single
        # timeout all mean that the cloud plan is unavailable, not that the
        # network is offline.  Keep the cloud controller and retry/SAFE_WAIT.
        offline = monitor.snapshot().status == NetworkStatus.OFFLINE
        cloud_reachable = not (connection_failed or (timed_out and offline))
        return None, None, cloud_reachable


def _install_cloud_plan(
    runtime: AdaptiveRuntime,
    task: TaskState,
    request_id: str,
    plan: Any,
    observer: EcoObserverAdapter,
    image: str,
    *,
    require_newer_version: bool,
) -> bool:
    first = plan.steps[0]
    try:
        met, confidence, evidence = observer.validate_preconditions(
            image, first.preconditions, task.ui_semantics
        )
    except Exception as exc:
        print(f"Cloud plan rejected: precondition validation failed ({exc})")
        met, confidence, evidence = False, 0.0, []
    if not met:
        print(f"Cloud plan rejected: first-step preconditions not met ({confidence:.2f}, {evidence})")
        _apply_validation_evidence_to_task(task, evidence)
    accepted, reason = runtime.accept_cloud_plan(
        task,
        plan,
        request_id,
        first_step_preconditions_met=met,
        require_newer_version=require_newer_version,
    )
    if not accepted:
        print(f"Cloud plan rejected: {reason}")
    return accepted


def _apply_validation_evidence_to_task(
    task: TaskState, evidence: list[str]
) -> None:
    """Refresh stale planner context with evidence from the latest screenshot."""
    summary = " ".join(str(item).strip() for item in evidence if str(item).strip())
    if not summary:
        return
    task.ui_semantics = summary
    task.recent_descriptions.append(summary)
    task.recent_descriptions = task.recent_descriptions[-5:]


async def _request_and_install_cloud_plan(
    planner: CloudPlannerClient | RPCCloudPlannerClient,
    monitor: ConnectivityMonitor,
    runtime: AdaptiveRuntime,
    task: TaskState,
    observer: EcoObserverAdapter,
    image: str,
    *,
    injected_failure: bool,
    require_newer_version: bool,
    validation_attempts: int = 3,
) -> tuple[bool, bool]:
    """Retry semantically invalid cloud plans without changing controllers."""
    for attempt in range(1, max(1, validation_attempts) + 1):
        request_id, plan, available = await _request_cloud_plan(
            planner, monitor, task, injected_failure=injected_failure
        )
        if not request_id or not plan:
            runtime.store.transition(
                task,
                "CLOUD_PLAN_REQUEST_FAILED",
                {
                    "failure_kind": task.last_failure_kind,
                    "cloud_reachable": available,
                },
            )
            return False, available
        try:
            installed = _install_cloud_plan(
                runtime,
                task,
                request_id,
                plan,
                observer,
                image,
                require_newer_version=require_newer_version,
            )
        finally:
            if isinstance(planner, CloudPlannerClient):
                planner.requests.complete(request_id)
        if installed:
            return True, True
        reason = task.invalidation_reason or "PLAN_VALIDATION_FAILED"
        task.failure_history.append(
            {
                "stage": "CLOUD_PLAN_VALIDATION",
                "reason": reason,
                "attempt": attempt,
            }
        )
        runtime.store.transition(
            task,
            "CLOUD_PLAN_RETRY_REQUESTED",
            {
                "reason": reason,
                "attempt": attempt,
                "failure_kind": task.last_failure_kind,
            },
        )
        print(
            f"Retrying cloud planning after validation rejection "
            f"({attempt}/{validation_attempts}): {reason}"
        )
    return False, True


def _task_completion_confirmed(
    task: TaskState,
    step: Any,
    observation: Any,
) -> bool:
    """Require explicit visible evidence that the complete user goal is finished."""
    if observation.task_progress != TaskProgress.TASK_COMPLETED:
        return False
    anchors = task.key_variables.get("completion_evidence") or []
    if isinstance(anchors, str):
        anchors = [anchors]
    if anchors:
        visible = _normalize_completion_evidence(
            " ".join([observation.after_ui_summary, *observation.evidence])
        )
        missing = [
            str(anchor)
            for anchor in anchors
            if _normalize_completion_evidence(anchor) not in visible
        ]
        if missing:
            print(f"TASK_COMPLETED rejected: missing deterministic evidence {missing}")
            return False
    ui_criteria = task.key_variables.get("completion_ui")
    if isinstance(ui_criteria, dict) and ui_criteria:
        matched, missing = _device_completion_evidence(ui_criteria)
        if not matched:
            print(f"TASK_COMPLETED rejected: device UI mismatch {missing}")
            return False
        print("TASK_COMPLETED device UI verification passed")
    return True


def _apply_observation_to_task(task: TaskState, observation: Any) -> None:
    """Make the latest observed UI available to the next planner decision."""
    summary = str(observation.after_ui_summary or "").strip()
    if not summary:
        return
    task.ui_semantics = summary
    if not task.recent_descriptions or task.recent_descriptions[-1] != summary:
        task.recent_descriptions.append(summary)
    task.recent_descriptions = task.recent_descriptions[-10:]
    task.observation_confidence = float(observation.confidence)


def _enter_local_if_allowed(
    runtime: AdaptiveRuntime,
    task: TaskState,
    monitor: ConnectivityMonitor,
    task_type: str,
    *,
    initial_task: bool,
) -> bool:
    network = monitor.snapshot()
    if initial_task:
        allowed, reasons = runtime.activate_offline_start(
            task,
            network,
            task_type=task_type,
            ui_observable=_ui_observable(task.ui_semantics),
            cloud_planning_unavailable=True,
        )
        if not allowed:
            print(f"SAFE_WAIT: {reasons}")
        return allowed
    runtime.orchestrator.begin_handover(task, "cloud_planning_unavailable")
    runtime.store.create_checkpoint(task, safe=not task.unresolved_side_effect_actions)
    admission = runtime.orchestrator.local_admission(
        task,
        network,
        task_type=task_type,
        ui_observable=_ui_observable(task.ui_semantics),
        needs_new_plan=True,
        cached_step_available=False,
        cloud_planning_unavailable=True,
    )
    if not admission.allowed:
        runtime.orchestrator.enter_safe_wait(
            task, admission.reasons, ["LOCAL_ADMISSION_CONDITIONS_SATISFIED"]
        )
        print(f"SAFE_WAIT: {admission.reasons}")
        return False
    runtime.store.create_checkpoint(task, safe=True)
    runtime.orchestrator.complete_local_handover(task, fresh_ui_observed=True)
    return True


def _enter_local_naive(
    runtime: AdaptiveRuntime,
    task: TaskState,
    task_type: str,
) -> bool:
    """Baseline transition that deliberately omits safe handover mechanics."""
    decision = runtime.whitelist.evaluate(
        task_type, task.normalized_goal, task.key_variables
    )
    if not decision.allowed:
        runtime.orchestrator.enter_safe_wait(
            task, [decision.reason], ["LOCAL_WHITELIST_MATCH"]
        )
        print(f"SAFE_WAIT: {[decision.reason]}")
        return False
    task.orchestrator_state = OrchestratorState.LOCAL
    task.current_controller = Controller.LOCAL
    task.current_step = None
    task.current_step_id = None
    task.plan_status = "INVALID"
    runtime.store.transition(
        task,
        "NAIVE_FAILOVER_TO_LOCAL",
        {"omitted": ["safe_checkpoint", "version_validation", "sync_ack"]},
    )
    print("NAIVE_FAILOVER controller=LOCAL sync=SKIPPED")
    return True


def _start_edge_only(
    runtime: AdaptiveRuntime,
    task: TaskState,
    task_type: str,
) -> bool:
    """Start the controlled edge-only baseline without consulting the cloud."""
    decision = runtime.whitelist.evaluate(
        task_type, task.normalized_goal, task.key_variables
    )
    if not decision.allowed:
        runtime.orchestrator.enter_safe_wait(
            task, [decision.reason], ["LOCAL_WHITELIST_MATCH"]
        )
        print(f"SAFE_WAIT: {[decision.reason]}")
        return False
    task.orchestrator_state = OrchestratorState.LOCAL
    task.current_controller = Controller.LOCAL
    runtime.store.transition(task, "EDGE_ONLY_STARTED", {})
    print("EDGE_ONLY controller=LOCAL cloud_planning=DISABLED")
    return True


def _resolve_escalation_for_method(
    method: str,
    escalation_result: dict[str, Any],
) -> dict[str, Any]:
    """Keep controlled baselines inside their declared controller boundary."""
    if method != "edge_only":
        return escalation_result

    resolved = dict(escalation_result)
    if resolved.get("trigger") == "LOCAL_BUDGET_EXHAUSTED":
        resolved["decision"] = "LOCAL_REPLAN"
    elif resolved.get("decision") == "REQUEST_CLOUD":
        # Edge-only may stop safely when local execution is out of scope, but it
        # must never request help from the cloud baseline.
        resolved["decision"] = "SAFE_WAIT"
    return resolved


def _cloud_unavailable_for_method(
    method: str,
    runtime: AdaptiveRuntime,
    task: TaskState,
    monitor: ConnectivityMonitor,
    task_type: str,
    *,
    initial_task: bool,
) -> bool:
    if method == "cloud_only":
        runtime.orchestrator.enter_safe_wait(
            task, ["CLOUD_PLANNER_UNAVAILABLE"], ["CLOUD_PLANNER_RECOVERED"]
        )
        print("CLOUD_ONLY waiting: cloud planner unavailable")
        return False
    if method == "naive_failover":
        return _enter_local_naive(runtime, task, task_type)
    return _enter_local_if_allowed(
        runtime, task, monitor, task_type, initial_task=initial_task
    )


def run_adaptive(*args, **kwargs) -> bool:
    """Run the async orchestration loop from a synchronous entry point."""
    return asyncio.run(run_adaptive_async(*args, **kwargs))


async def run_adaptive_async(
    eco_agent: DeviceAgent,
    config_loader: ConfigLoader,
    goal: str,
    *,
    task_type: str,
    task_parameters: dict[str, Any],
    max_actions: int,
    transport: str | None = None,
    method: str = "full",
    fault_schedule: Optional[FaultSchedule] = None,
    ui_perturbation: Optional[UiPerturbationSchedule] = None,
    official_completion_check: Optional[Callable[[], bool]] = None,
    action_event_callback: Optional[Callable[[dict[str, Any]], None]] = None,
) -> bool:
    if method not in {"cloud_only", "edge_only", "naive_failover", "full"}:
        raise ValueError(f"Unsupported experiment method: {method}")
    fault_schedule = fault_schedule or FaultSchedule()
    ui_perturbation = ui_perturbation or UiPerturbationSchedule()
    adaptive_config = config_loader.get_adaptive_config()
    rpc_config = adaptive_config.get("rpc", {})
    rpc_address = (rpc_config.get("host", "127.0.0.1"), int(rpc_config.get("port", 9006)))
    rpc_key = os.environ.get(rpc_config.get("api_key_env_var", "ADAPTIVE_AGENT_RPC_API_KEY"))
    runtime = AdaptiveRuntime.from_config_loader(config_loader)
    local_admission = runtime.whitelist.evaluate(task_type, goal.strip(), task_parameters)
    print(
        "Local fallback whitelist: "
        f"task_type={task_type!r} allowed={local_admission.allowed} "
        f"reason={local_admission.reason}"
    )
    print(f"Adaptive controller policy: {method}")
    monitor = ConnectivityMonitor(
        _connectivity_config(adaptive_config.get("connectivity", {}))
    )
    safety = SafetyManager(runtime.store)
    coordinator = ActionCoordinator(runtime.store, safety)
    escalation = EscalationDetector(
        retry_limit=int(adaptive_config.get("local_retry_limit", 2)),
        no_progress_limit=int(adaptive_config.get("no_progress_limit", 2)),
    )
    executor = DeviceExecutorAdapter(eco_agent)
    observer = DeviceObserverAdapter(eco_agent)
    planning_transport = transport or adaptive_config.get("planning_transport", "http")
    if planning_transport == "rpc":
        cloud = RPCCloudPlannerClient(
            AsyncRPCClient(*rpc_address, timeout=float(rpc_config.get("planning_timeout_seconds", 60))),
            rpc_key,
        )
    elif planning_transport == "http":
        cloud = CloudPlannerClient.from_config_loader(config_loader)
    else:
        raise ValueError(f"Unsupported adaptive planning transport: {planning_transport}")

    sync_config = adaptive_config.get("sync", {})
    sync_transport = transport or str(sync_config.get("transport", "http")).lower()
    if sync_transport == "memory":
        sync_client = InMemorySyncClient()
    elif sync_transport == "http":
        sync_key_env = sync_config.get("api_key_env_var")
        sync_client = HttpCloudSyncClient(
            sync_config.get("api_url", "http://127.0.0.1:8804/v1/sync"),
            api_key=get_sync_api_key(sync_key_env),
            timeout_seconds=float(sync_config.get("timeout_seconds", 15)),
            max_retries=int(sync_config.get("max_retries", 3)),
        )
    elif sync_transport == "rpc":
        sync_client = RPCCloudSyncClient(
            AsyncRPCClient(*rpc_address, timeout=float(sync_config.get("timeout_seconds", 15))),
            api_key=rpc_key,
            max_retries=int(sync_config.get("max_retries", 3)),
        )
    else:
        raise ValueError(f"Unsupported adaptive sync transport: {sync_transport}")

    print("Capturing initial UI and creating a durable checkpoint...")
    image, screenshot_ref = _capture()
    ui_semantics = eco_agent._infer_description(image)
    task = runtime.initialize_task(
        goal,
        task_type=task_type,
        key_variables=task_parameters,
        ui_semantics=ui_semantics,
        screenshot_ref=screenshot_ref,
        cloud_available=True,
    )
    if method == "edge_only":
        if not _start_edge_only(runtime, task, task_type):
            return False
    else:
        await _probe_cloud(monitor, cloud)
        installed, cloud_available = await _request_and_install_cloud_plan(
            cloud,
            monitor,
            runtime,
            task,
            observer,
            image,
            injected_failure=False,
            require_newer_version=False,
        )
        if cloud_available and not installed:
            runtime.orchestrator.enter_safe_wait(
                task, ["PLAN_INVALID"], ["VALID_CLOUD_PLAN"]
            )
            return False
        if not cloud_available and not _cloud_unavailable_for_method(
            method, runtime, task, monitor, task_type, initial_task=True
        ):
            return False

    for action_number in range(1, max_actions + 1):
        print(
            f"\n[adaptive action {action_number}/{max_actions}] "
            f"state={task.orchestrator_state.value} controller={task.current_controller.value} "
            f"version={task.state_version}"
        )
        if task.orchestrator_state in {
            OrchestratorState.COMPLETED, OrchestratorState.ABORTED, OrchestratorState.SAFE_WAIT
        }:
            break

        fault_active = fault_schedule.active(
            action_number,
            task,
            before_cloud_replan=(
                task.current_controller == Controller.CLOUD
                and task.current_step is None
                and task.plan_status == "INVALID"
            ),
        )
        if fault_schedule.trigger_action == action_number and fault_active:
            runtime.store.transition(
                task,
                "FAULT_TRIGGERED",
                {
                    "action_number": action_number,
                    "reason": fault_schedule.trigger_reason,
                    "duration_actions": fault_schedule.duration_actions,
                },
            )
        print(f"fault_phase={fault_schedule.phase(action_number)} planner_blocked={fault_active}")
        if method != "edge_only":
            await _probe_cloud(
                monitor,
                cloud,
                injected_failure=fault_active,
            )
        network = monitor.snapshot()
        print(f"network={network.status.value} valid={network.observation_valid}")

        if ui_perturbation.active(action_number):
            keycode = "KEYCODE_HOME" if ui_perturbation.kind == "home" else "KEYCODE_BACK"
            serial = os.environ.get("ANDROID_SERIAL")
            command = ["adb"]
            if serial:
                command += ["-s", serial]
            command += ["shell", "input", "keyevent", keycode]
            completed = subprocess.run(command, capture_output=True, text=True, check=False)
            if completed.returncode != 0:
                runtime.orchestrator.enter_safe_wait(
                    task, ["UI_PERTURBATION_FAILED"], ["ADB_AVAILABLE"]
                )
                print(f"UI perturbation failed: {completed.stderr.strip()}")
                break
            time.sleep(eco_agent.wait_after_action_seconds)
            image, screenshot_ref = _capture()
            task.screenshot_ref = screenshot_ref
            task.ui_semantics = eco_agent._infer_description(image)
            task.recent_descriptions.append(task.ui_semantics)
            runtime.store.transition(
                task,
                "UI_PERTURBATION_INJECTED",
                {
                    "kind": ui_perturbation.kind,
                    "action_number": action_number,
                    "screenshot_ref": screenshot_ref,
                },
            )
            print(
                f"ui_perturbation={ui_perturbation.kind} "
                f"at_action={action_number} applied=True"
            )
            if ui_perturbation.invalidate_cached_plan:
                if task.current_step is not None:
                    task.current_step.status = StepStatus.INVALID
                task.plan_status = "INVALID"
                task.invalidation_reason = "EXPERIMENTAL_UI_DRIFT"
                task.current_step = None
                task.current_step_id = None
                runtime.store.transition(
                    task,
                    "PLAN_INVALIDATED",
                    {
                        "reason": task.invalidation_reason,
                        "source": "experiment_oracle",
                        "action_number": action_number,
                    },
                )
                print(
                    "cache_invalidation=EXPERIMENTAL_UI_DRIFT "
                    "source=experiment_oracle applied=True"
                )

        if (
            method == "full"
            and task.orchestrator_state == OrchestratorState.LOCAL
            and network.status == NetworkStatus.STABLE
        ):
            print("Starting LOCAL -> SYNC handback...")
            runtime.orchestrator.begin_sync(task)
            try:
                sync_batch_id, sync_ack = await runtime.orchestrator.synchronize_async(task, sync_client)
            except (OSError, EOFError, RuntimeError, ValueError) as exc:
                runtime.orchestrator.enter_safe_wait(
                    task, ["SYNC_FAILED"], ["NETWORK_STABLE_AND_SYNC_COMPLETE"]
                )
                print(f"Cloud synchronization failed ({type(exc).__name__})")
                break
            print(
                f"SYNC_ACKNOWLEDGED batch_id={sync_batch_id} "
                f"state_version={sync_ack.accepted_state_version}"
            )
            installed, available = await _request_and_install_cloud_plan(
                cloud,
                monitor,
                runtime,
                task,
                observer,
                image,
                injected_failure=fault_active,
                require_newer_version=True,
            )
            if not available:
                runtime.orchestrator.enter_safe_wait(
                    task, ["NETWORK_UNAVAILABLE"], ["NETWORK_STABLE_AND_SYNC_COMPLETE"]
                )
                break
            if not installed:
                runtime.orchestrator.enter_safe_wait(task, ["PLAN_INVALID"], ["VALID_CLOUD_PLAN"])
                break
            runtime.orchestrator.complete_cloud_sync(task, candidate_plan_validated=True)
            print("SYNC_COMPLETED controller=CLOUD")

        if (
            method == "naive_failover"
            and task.orchestrator_state == OrchestratorState.LOCAL
            and network.status == NetworkStatus.STABLE
        ):
            print("NAIVE_FAILOVER returning to cloud without sync...")
            installed, available = await _request_and_install_cloud_plan(
                cloud,
                monitor,
                runtime,
                task,
                observer,
                image,
                injected_failure=fault_active,
                require_newer_version=False,
            )
            if available and installed:
                task.orchestrator_state = OrchestratorState.CLOUD
                task.current_controller = Controller.CLOUD
                runtime.store.transition(
                    task, "NAIVE_RETURN_TO_CLOUD", {"sync": "SKIPPED"}
                )
                print("NAIVE_FAILOVER controller=CLOUD sync=SKIPPED")

        if task.current_step is None:
            if task.current_controller == Controller.LOCAL:
                decision = runtime.whitelist.evaluate(task_type, task.normalized_goal, task.key_variables)
                if not decision.allowed or not decision.rule:
                    runtime.orchestrator.enter_safe_wait(
                        task, [decision.reason], ["LOCAL_WHITELIST_MATCH"]
                    )
                    break
                try:
                    local_step_id = runtime.create_local_step(task, decision.rule.allowed_actions)
                except Exception as exc:
                    runtime.orchestrator.enter_safe_wait(
                        task,
                        ["LOCAL_PLANNER_UNAVAILABLE"],
                        ["LOCAL_PLANNER_RETURNS_VALID_JSON"],
                    )
                    print(f"Local Mini-Planner unavailable: {exc}")
                    break
                if local_step_id is None:
                    runtime.orchestrator.enter_safe_wait(
                        task, [task.blocked_reason or "LOCAL_PLANNER_BLOCKED"], ["PLANNER_CAN_PROCEED"]
                    )
                    break
            else:
                installed, available = await _request_and_install_cloud_plan(
                    cloud,
                    monitor,
                    runtime,
                    task,
                    observer,
                    image,
                    injected_failure=fault_active,
                    require_newer_version=True,
                )
                if not available:
                    if not _cloud_unavailable_for_method(
                        method,
                        runtime,
                        task,
                        monitor,
                        task_type,
                        initial_task=False,
                    ):
                        break
                    continue
                if not installed:
                    runtime.orchestrator.enter_safe_wait(
                        task, ["PLAN_INVALID"], ["VALID_CLOUD_PLAN"]
                    )
                    break

        step = task.current_step
        if step is None:
            continue
        if network.status == NetworkStatus.OFFLINE and task.current_controller == Controller.CLOUD and not step.offline_allowed:
            task.plan_status = "INVALID"
            task.invalidation_reason = "STEP_NOT_ALLOWED_OFFLINE"
            runtime.store.transition(task, "PLAN_INVALIDATED", {"reason": task.invalidation_reason})
            task.current_step = None
            task.current_step_id = None
            if not _cloud_unavailable_for_method(
                method,
                runtime,
                task,
                monitor,
                task_type,
                initial_task=False,
            ):
                break
            continue

        try:
            preconditions_met, confidence, evidence = observer.validate_preconditions(
                image, step.preconditions, task.ui_semantics
            )
        except Exception as exc:
            task.last_failure_kind = FailureKind.OBSERVER_UNAVAILABLE.value
            runtime.orchestrator.enter_safe_wait(
                task, ["UI_NOT_OBSERVABLE"], ["OBSERVER_RECOVERED"]
            )
            print(f"Precondition validation failed: {exc}")
            break
        if not preconditions_met:
            step.status = StepStatus.INVALID
            task.plan_status = "INVALID"
            runtime.store.transition(
                task,
                "STEP_INVALIDATED",
                {"confidence": confidence, "evidence": evidence},
            )
            task.current_step = None
            task.current_step_id = None
            continue

        print(f"Executing step: {step.step}")
        print(f"Expectation: {step.expectation}")
        candidate = executor.propose(step, image, task)
        repeat_reason = repeated_action_block_reason(task, candidate)
        if repeat_reason:
            recent = task.current_step_attempts[-2:]
            print(
                "Action blocked:", repeat_reason,
                "recent_attempts=",
                json.dumps(
                    [
                        {
                            "action_type": item.action_type,
                            "parameters": item.parameters,
                            "after_ui_summary": item.after_ui_summary,
                            "step_progress": item.step_progress,
                        }
                        for item in recent
                    ],
                    ensure_ascii=False,
                ),
            )
            task.failure_history.append(
                {
                    "stage": "ACTION_DEDUPLICATION",
                    "reason": repeat_reason,
                    "step": step.step,
                    "attempts": len(recent),
                }
            )
            step.status = StepStatus.INVALID
            task.plan_status = "INVALID"
            task.invalidation_reason = repeat_reason
            task.last_failure_kind = FailureKind.EXECUTOR_ERROR.value
            task.current_step = None
            task.current_step_id = None
            task.current_step_attempt_count = 0
            runtime.store.transition(
                task,
                "REPEATED_ACTION_BLOCKED",
                {
                    "reason": repeat_reason,
                    "failure_kind": task.last_failure_kind,
                    "action_type": candidate.action_type,
                    "parameters": candidate.parameters,
                },
            )
            if task.current_controller == Controller.LOCAL:
                runtime.orchestrator.enter_safe_wait(
                    task,
                    ["LOCAL_STEP_ATTEMPT_BUDGET_EXHAUSTED"],
                    ["NETWORK_STABLE_FOR_CLOUD_REPLAN"],
                )
                break
            continue
        decision = coordinator.prepare(
            task,
            candidate,
            network.status,
            persistent_side_effect=step.risk_level != RiskLevel.LOW,
            ui_preconditions_met=True,
        )
        if decision.decision == SafetyDecisionType.REQUIRE_CONFIRMATION:
            answer = input(
                f"Confirm {candidate.action_type} on {candidate.target_ref}? [y/N]: "
            ).strip().lower()
            if answer not in {"y", "yes"}:
                coordinator.reject_confirmation(task, candidate)
                runtime.orchestrator.enter_safe_wait(
                    task, ["USER_CONFIRMATION_REQUIRED"], ["VALID_USER_CONFIRMATION"]
                )
                break
            decision = coordinator.prepare(
                task,
                candidate,
                network.status,
                persistent_side_effect=step.risk_level != RiskLevel.LOW,
                ui_preconditions_met=True,
                confirmation_token=decision.confirmation_token,
            )
        if decision.decision != SafetyDecisionType.ALLOW:
            runtime.orchestrator.enter_safe_wait(
                task, [decision.reason_code], decision.required_conditions
            )
            break

        before_image = image
        before_screenshot_ref = task.screenshot_ref
        after_holder: dict[str, str] = {}

        def observe_execution(execution):
            time.sleep(eco_agent.wait_after_action_seconds)
            after_holder["image"], after_holder["screenshot_ref"] = _capture()
            execution.before_screenshot_ref = before_screenshot_ref
            execution.after_screenshot_ref = after_holder["screenshot_ref"]
            task.screenshot_ref = after_holder["screenshot_ref"]
            return observer.observe(
                candidate.action_id,
                before_image,
                after_holder["image"],
                step,
                task,
                action_type=execution.action_type,
            )

        execution, observation = coordinator.execute_and_observe(
            task,
            candidate,
            decision,
            executor.execute,
            observe_execution,
        )
        image = after_holder.get("image", before_image)
        task.screenshot_ref = after_holder.get("screenshot_ref", task.screenshot_ref)
        _apply_observation_to_task(task, observation)
        facts_before = {
            key: (fact.status, fact.observed_value)
            for key, fact in task.goal_facts.items()
        }
        update_goal_facts(task, observation, step)
        facts_changed = {
            key: {
                "status": fact.status,
                "observed_value": fact.observed_value,
                "evidence": fact.evidence,
            }
            for key, fact in task.goal_facts.items()
            if facts_before.get(key) != (fact.status, fact.observed_value)
        }
        if facts_changed:
            runtime.store.transition(
                task,
                "GOAL_FACTS_UPDATED",
                {
                    "facts": facts_changed,
                    "remaining_goal_keys": list(task.remaining_goal_keys),
                },
            )
        runtime.store.transition(
            task,
            "UI_SEMANTICS_UPDATED",
            {
                "observation_id": observation.observation_id,
                "confidence": observation.confidence,
                "ui_semantics": task.ui_semantics,
            },
        )
        print("Action:", execution.action_type)
        print("ADB command:", execution.adb_command or "none")
        print("ADB return code:", execution.return_code)
        if execution.error:
            print("Execution error:", execution.error)
        print("Description:\n", observation.after_ui_summary)
        print(
            "Summary:\n",
            json.dumps(
                {
                    "action_result": observation.action_result.value,
                    "ui_changed": observation.ui_changed,
                    "step_progress": observation.step_progress.value,
                    "task_progress": observation.task_progress.value,
                    "evidence": observation.evidence,
                    "confidence": observation.confidence,
                    "uncertainty_reason": observation.uncertainty_reason,
                },
                ensure_ascii=False,
                indent=2,
            ),
        )
        print(
            f"action={observation.action_result.value} "
            f"step={observation.step_progress.value} task={observation.task_progress.value}"
        )
        official_completed = False
        if official_completion_check is not None:
            try:
                official_completed = bool(official_completion_check())
            except Exception as exc:
                print(f"Official evaluator error: {exc}")
        if action_event_callback is not None:
            action_event_callback(
                {
                    "action_number": action_number,
                    "controller": task.current_controller.value,
                    "orchestrator_state": task.orchestrator_state.value,
                    "action_result": observation.action_result.value,
                    "step_progress": observation.step_progress.value,
                    "task_progress": observation.task_progress.value,
                    "official_completed": official_completed,
                }
            )
        if official_completion_check is not None:
            # Benchmark runs must use the official evaluator as the sole source of
            # task completion.  The learned observer may still complete the current
            # semantic step, but it cannot terminate an AndroidWorld episode.
            if official_completed:
                mark_all_officially_achieved(
                    task, "AndroidWorld official evaluator confirmed completion"
                )
                runtime.orchestrator.complete(
                    task,
                    {
                        "source": "ANDROID_WORLD_OFFICIAL_EVALUATOR",
                        "observation_id": observation.observation_id,
                    },
                )
                print("Task completed successfully (AndroidWorld official evaluator).")
                return True
            if observation.task_progress == TaskProgress.TASK_COMPLETED:
                print(
                    "Observer TASK_COMPLETED ignored: AndroidWorld official evaluator "
                    "has not confirmed the goal."
                )
                # Saving/submitting can succeed while the exact benchmark goal
                # state is still wrong. Continuing the remainder of that plan
                # cannot repair the mismatch, so immediately replan from the
                # current UI with the official rejection in failure history.
                task.failure_history.append(
                    {
                        "stage": "OFFICIAL_COMPLETION_CHECK",
                        "reason": "OFFICIAL_EVALUATOR_REJECTED_OBSERVER_COMPLETION",
                        "step": step.step,
                        "expectation": step.expectation,
                        "latest_ui": task.ui_semantics,
                        "latest_evidence": list(observation.evidence),
                        "executed_action": {
                            "action_type": candidate.action_type,
                            "parameters": candidate.parameters,
                        },
                    }
                )
                step.status = StepStatus.INVALID
                task.plan_status = "INVALID"
                task.invalidation_reason = (
                    "OFFICIAL_EVALUATOR_REJECTED_OBSERVER_COMPLETION"
                )
                task.current_step = None
                task.current_step_id = None
                task.current_step_attempt_count = 0
                task.current_step_attempts = []
                task.no_progress_count = 0
                runtime.store.transition(
                    task,
                    "OFFICIAL_GOAL_MISMATCH_REPAIR_REQUESTED",
                    {
                        "reason": task.invalidation_reason,
                        "failed_step": step.step,
                        "latest_ui": task.ui_semantics,
                    },
                )
                print(
                    "Plan invalidated: official evaluator rejected the observed "
                    "completion; requesting a goal-state repair plan."
                )
                continue
        elif _task_completion_confirmed(task, step, observation):
            runtime.orchestrator.complete(task, {"observation_id": observation.observation_id})
            print("Task completed successfully.")
            return True
        if observation.action_result in {ActionResult.UNCERTAIN, ActionResult.EXECUTION_ERROR}:
            if candidate.ledger_required:
                wait_reason = "UNKNOWN_SIDE_EFFECT"
            elif observation.uncertainty_reason and observation.uncertainty_reason.startswith("Observer error:"):
                wait_reason = "OBSERVER_UNAVAILABLE"
                task.last_failure_kind = FailureKind.OBSERVER_UNAVAILABLE.value
            else:
                wait_reason = "ACTION_RESULT_UNCERTAIN"
                task.last_failure_kind = FailureKind.EXECUTOR_ERROR.value
            runtime.orchestrator.enter_safe_wait(
                task,
                [wait_reason],
                ["ACTION_RESULT_SETTLED" if candidate.ledger_required else "OBSERVER_RECOVERED"],
            )
            break
        if observation.step_progress == StepProgress.STEP_COMPLETED:
            runtime.advance_step(task)
            continue
        if (
            task.current_controller == Controller.CLOUD
            and task.current_step_attempt_count
            >= int(adaptive_config.get("cloud_step_attempt_limit", 3))
        ):
            attempts = task.current_step_attempt_count
            task.failure_history.append(
                {
                    "stage": "CLOUD_STEP_EXECUTION",
                    "reason": "STEP_ATTEMPT_BUDGET_EXHAUSTED",
                    "step": step.step,
                    "expectation": step.expectation,
                    "attempts": attempts,
                    "latest_ui": task.ui_semantics,
                    "latest_evidence": list(observation.evidence),
                }
            )
            step.status = StepStatus.INVALID
            task.plan_status = "INVALID"
            task.invalidation_reason = "CLOUD_STEP_REPAIR_REQUIRED"
            task.last_failure_kind = FailureKind.EXECUTOR_ERROR.value
            task.current_step = None
            task.current_step_id = None
            task.current_step_attempt_count = 0
            task.no_progress_count = 0
            runtime.store.transition(
                task,
                "CLOUD_PLAN_REPAIR_REQUESTED",
                {
                    "reason": task.invalidation_reason,
                    "failed_step": step.step,
                    "attempts": attempts,
                    "failure_kind": task.last_failure_kind,
                    "latest_ui": task.ui_semantics,
                },
            )
            print(
                "Cloud plan repair requested after repeated incomplete "
                f"step attempts ({attempts})."
            )
            continue
        if task.current_controller == Controller.LOCAL:
            whitelist_decision = runtime.whitelist.evaluate(
                task_type, task.normalized_goal, task.key_variables
            )
            escalation_result = escalation.decide(
                task,
                network.status,
                whitelist_allowed=whitelist_decision.allowed,
                ui_recognized=observation.confidence >= 0.5,
                step_still_applicable=observation.step_progress == StepProgress.IN_PROGRESS,
            )
            escalation_result = _resolve_escalation_for_method(
                method, escalation_result
            )
            print(f"escalation={escalation_result['decision']} ({escalation_result['trigger']})")
            if escalation_result["decision"] == "LOCAL_REPLAN":
                if (
                    method == "edge_only"
                    and escalation_result["trigger"] == "LOCAL_BUDGET_EXHAUSTED"
                ):
                    step.status = StepStatus.INVALID
                    task.plan_status = "INVALID"
                    task.invalidation_reason = "EDGE_ONLY_LOCAL_BUDGET_EXHAUSTED"
                    task.current_step_attempt_count = 0
                    task.current_step_attempts = []
                    task.no_progress_count = 0
                    task.local_retry_count = 0
                    runtime.store.transition(
                        task,
                        "EDGE_ONLY_LOCAL_REPLAN_REQUESTED",
                        {"reason": task.invalidation_reason},
                    )
                task.current_step = None
                task.current_step_id = None
            elif escalation_result["decision"] == "REQUEST_CLOUD":
                if network.status == NetworkStatus.STABLE:
                    step.status = StepStatus.INVALID
                    task.plan_status = "INVALID"
                    task.invalidation_reason = "LOCAL_STEP_ATTEMPT_BUDGET_EXHAUSTED"
                    task.last_failure_kind = FailureKind.EXECUTOR_ERROR.value
                    task.current_step = None
                    task.current_step_id = None
                    runtime.store.transition(
                        task,
                        "LOCAL_CLOUD_REPLAN_REQUESTED",
                        {
                            "reason": task.invalidation_reason,
                            "failure_kind": task.last_failure_kind,
                            "attempts": task.current_step_attempt_count,
                        },
                    )
                    # Remain LOCAL until the next loop performs the complete
                    # LOCAL -> SYNC -> validated CLOUD handback protocol.
                    continue
                else:
                    runtime.orchestrator.enter_safe_wait(
                        task, [escalation_result["trigger"]], ["NETWORK_STABLE"]
                    )
                    break
            elif escalation_result["decision"] == "SAFE_WAIT":
                runtime.orchestrator.enter_safe_wait(
                    task, [escalation_result["trigger"]], ["BLOCKING_CONDITION_RESOLVED"]
                )
                break
        elif (
            observation.action_result == ActionResult.FAILED
            and task.local_retry_count >= int(adaptive_config.get("local_retry_limit", 2))
        ) or observation.step_progress == StepProgress.STEP_BLOCKED:
            step.status = StepStatus.INVALID
            task.plan_status = "INVALID"
            task.invalidation_reason = "CLOUD_STEP_RETRY_BUDGET_EXHAUSTED"
            task.current_step = None
            task.current_step_id = None
            runtime.store.transition(
                task, "STEP_INVALIDATED", {"reason": task.invalidation_reason}
            )

    if task.orchestrator_state == OrchestratorState.SAFE_WAIT:
        print(f"Task paused in SAFE_WAIT: {task.wait_reasons}")
    else:
        print("Reached the adaptive action limit without confirmed completion.")
    return False
