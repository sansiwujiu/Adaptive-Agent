"""Run Adaptive-Agent on one reproducible AndroidWorld task instance."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from contextlib import redirect_stderr, redirect_stdout
import json
import os
from pathlib import Path
import random
import shutil
import sys
import tempfile
import time
from typing import Any

import infer
from agent.device import DeviceAgent
from agent.naming import DEFAULT_EXECUTOR, EXECUTOR_NAMES, normalize_executor_name
from config import load_config
from integrations.android_world import AndroidWorldAdapter
from adaptive.cli import run_adaptive
from adaptive.fault_injection import FaultSchedule, UiPerturbationSchedule


class _Tee:
    """Write console output to the terminal and a durable experiment log."""

    def __init__(self, *streams: Any):
        self.streams = streams

    def write(self, value: str) -> int:
        for stream in self.streams:
            stream.write(value)
        return len(value)

    def flush(self) -> None:
        for stream in self.streams:
            stream.flush()

    def isatty(self) -> bool:
        return any(bool(getattr(stream, "isatty", lambda: False)()) for stream in self.streams)


def _import_android_world():
    try:
        from android_world import registry
        from android_world.env import env_launcher
    except ImportError as exc:
        raise RuntimeError(
            "AndroidWorld is not installed in this Python environment. "
            "Clone google-research/android_world and run `pip install -e .`."
        ) from exc
    return registry, env_launcher


def _required_setup_apps(task_type: Any, setup_module: Any) -> tuple[Any, ...]:
    """Select only the AndroidWorld apps declared by the current task."""
    declared_names = {
        str(name).strip().lower()
        for name in getattr(task_type, "app_names", ())
        if str(name).strip()
    }
    selected = tuple(
        app
        for app in setup_module._APPS
        if str(app.app_name).strip().lower() in declared_names
    )
    if selected:
        return selected
    # Keep AndroidWorld's task-name convention as a fallback for task classes
    # that do not expose app_names.
    return tuple(
        setup_module.get_app_list_to_setup([task_type.__name__]) or ()
    )


def _resolve_adb_path(value: str | None) -> str:
    adb_path = value or shutil.which("adb")
    if not adb_path:
        raise RuntimeError("adb was not found. Pass --adb-path or add it to PATH.")
    resolved = str(Path(adb_path).expanduser().resolve())
    # Make a custom --adb-path visible to the device agent's subprocesses.
    os.environ["PATH"] = str(Path(resolved).parent) + os.pathsep + os.environ.get(
        "PATH", ""
    )
    return resolved


def _make_device_agent(
    agent_name: str,
    config_path: str,
    cloud_profile: str | None = None,
) -> DeviceAgent:
    config = load_config(config_path)
    config.set_llm_profile(cloud_profile)
    model_name = config.get_llm_config().get("model_name", "gpt-4o")
    executor = normalize_executor_name(agent_name)
    return DeviceAgent(
        infer.Gpt4Wrapper(model_name, config_loader=config),
        infer.SLMWrapper(executor, config_loader=config),
        name=executor,
        config_loader=config,
    )


def _json_safe(value: Any) -> Any:
    """Round-trip arbitrary task metadata into JSON-compatible values."""

    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def _fault_status(schedule: FaultSchedule) -> str:
    if not schedule.enabled:
        return "NOT_CONFIGURED"
    return "TRIGGERED" if schedule.triggered else "FAULT_NOT_TRIGGERED"


@contextmanager
def _android_env_windows_tempfile_compat():
    """Keep blob APKs visible to ADB on Windows with Python earlier than 3.12."""
    if os.name != "nt" or sys.version_info >= (3, 12):
        yield
        return
    original = tempfile.NamedTemporaryFile
    created: list[str] = []

    def named_tempfile(*args: Any, **kwargs: Any):
        if kwargs.get("suffix") == ".apk" and "delete" not in kwargs:
            kwargs["delete"] = False
            handle = original(*args, **kwargs)
            created.append(handle.name)
            return handle
        return original(*args, **kwargs)

    tempfile.NamedTemporaryFile = named_tempfile
    try:
        yield
    finally:
        tempfile.NamedTemporaryFile = original
        for path in created:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError:
                pass


def run_one(args: argparse.Namespace) -> dict[str, Any]:
    registry_module, env_launcher = _import_android_world()
    task_registry = registry_module.TaskRegistry()
    tasks = task_registry.get_registry(task_registry.ANDROID_WORLD_FAMILY)
    if args.list_tasks:
        for task_name in sorted(tasks):
            print(task_name)
        return {"tasks": sorted(tasks)}
    if args.task not in tasks:
        suggestions = ", ".join(sorted(tasks)[:10])
        raise ValueError(f"Unknown task {args.task!r}. Example tasks: {suggestions}")

    adb_path = _resolve_adb_path(args.adb_path)
    os.environ["ANDROID_SERIAL"] = args.android_serial or f"emulator-{args.console_port}"

    random.seed(args.seed)
    task_type = tasks[args.task]
    params = task_type.generate_random_params()
    task = task_type(params)
    max_steps = args.max_steps

    env = None
    initialized = False
    started_at = float(getattr(args, "_started_at", time.time()))
    interactions: list[dict[str, Any]] = []
    score = 0.0
    stop_reason = "max_steps"
    try:
        with _android_env_windows_tempfile_compat():
            env = env_launcher.load_and_setup_env(
                console_port=args.console_port,
                # Upstream setup initializes every benchmark app and can fail
                # on an unrelated app before the requested task starts.
                emulator_setup=False,
                freeze_datetime=True,
                adb_path=adb_path,
                grpc_port=args.grpc_port,
            )
            if args.perform_emulator_setup:
                from android_world.env.setup_device import setup as device_setup

                required_apps = _required_setup_apps(task_type, device_setup)
                if not required_apps:
                    raise RuntimeError(
                        f"No AndroidWorld setup app could be resolved for {args.task}"
                    )
                print(
                    "Setting up apps required by this task only: "
                    + ", ".join(app.app_name for app in required_apps)
                )
                device_setup.setup_apps(env, app_list=required_apps)
        env.reset(go_home=True)
        task.initialize_task(env)
        initialized = True

        print(f"Task: {args.task}")
        print(f"Goal: {task.goal}")
        print(f"Seed: {args.seed}; max_steps: {max_steps}")
        if args.runtime == "legacy":
            adapter = AndroidWorldAdapter(
                env,
                _make_device_agent(args.agent, args.config, args.cloud_profile),
                transition_pause=args.transition_pause,
            )
            for _ in range(max_steps):
                response = adapter.step(task.goal)
                interactions.append(_json_safe(response.data))
                score = float(task.is_successful(env))
                if score >= 1.0:
                    stop_reason = "official_evaluator_success"
                    break
                if response.done:
                    stop_reason = (
                        "agent_error" if response.data.get("error") else "agent_done"
                    )
                    break
        else:
            config = load_config(args.config)
            config.set_llm_profile(args.cloud_profile)
            device_agent = _make_device_agent(
                args.agent, args.config, args.cloud_profile
            )

            def official_completion_check() -> bool:
                return float(task.is_successful(env)) >= 1.0

            def record_action(event: dict[str, Any]) -> None:
                interactions.append(_json_safe(event))

            fault_schedule = FaultSchedule(
                start_action=args.fault_at_action,
                duration_actions=args.fault_duration_actions,
                after_fact=args.fault_after_fact,
                after_step=args.fault_after_step,
                before_cloud_replan=args.fault_before_cloud_replan,
            )
            adaptive_completed = run_adaptive(
                device_agent,
                config,
                task.goal,
                task_type="ANDROID_WORLD_TASK",
                # Preserve AndroidWorld's generated parameters in the durable task
                # state.  The local planner can then validate target-specific steps
                # (for example, app_name=settings) instead of relying on prose alone.
                task_parameters={"task_name": args.task, **_json_safe(params)},
                max_actions=max_steps,
                method=args.method,
                fault_schedule=fault_schedule,
                ui_perturbation=UiPerturbationSchedule(
                    at_action=args.ui_perturb_at_action,
                    kind=args.ui_perturbation,
                    invalidate_cached_plan=args.invalidate_plan_on_perturbation,
                ),
                official_completion_check=official_completion_check,
                action_event_callback=record_action,
            )
            score = float(task.is_successful(env))
            if score >= 1.0:
                stop_reason = "official_evaluator_success"
            elif adaptive_completed:
                stop_reason = "agent_claimed_done_official_evaluator_failed"
            else:
                stop_reason = "adaptive_runtime_stopped"
            if fault_schedule.enabled and not fault_schedule.triggered:
                stop_reason = "FAULT_NOT_TRIGGERED"
    finally:
        if env is not None:
            if initialized:
                try:
                    task.tear_down(env)
                except Exception as exc:
                    print(f"Warning: task tear_down failed: {exc}", file=sys.stderr)
            env.close()

    result = {
        "task": args.task,
        "goal": task.goal,
        "params": _json_safe(params),
        "seed": args.seed,
        "agent": args.agent,
        "runtime": args.runtime,
        "method": args.method if args.runtime == "adaptive" else None,
        "cloud_profile": args.cloud_profile,
        "fault_at_action": args.fault_at_action,
        "fault_duration_actions": args.fault_duration_actions,
        "fault_after_fact": args.fault_after_fact,
        "fault_after_step": args.fault_after_step,
        "fault_before_cloud_replan": args.fault_before_cloud_replan,
        "fault_status": (
            _fault_status(fault_schedule)
            if args.runtime == "adaptive"
            else "NOT_CONFIGURED"
        ),
        "fault_trigger_reason": (
            fault_schedule.trigger_reason if args.runtime == "adaptive" else None
        ),
        "ui_perturb_at_action": args.ui_perturb_at_action,
        "ui_perturbation": (
            args.ui_perturbation if args.ui_perturb_at_action is not None else None
        ),
        "invalidate_plan_on_perturbation": args.invalidate_plan_on_perturbation,
        "score": score,
        "success": score >= 1.0,
        "stop_reason": stop_reason,
        "steps_used": len(interactions),
        "max_steps": max_steps,
        "duration_seconds": round(time.time() - started_at, 3),
        "android_serial": os.environ["ANDROID_SERIAL"],
        "interactions": interactions,
    }
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"{args.task}_seed{args.seed}_{int(started_at)}.json"
    result["output_path"] = str(output_path.resolve())
    log_path = getattr(args, "_log_path", None)
    if log_path:
        result["log_path"] = str(Path(log_path).resolve())
    output_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"Official score: {score:.3f}; result: {result['output_path']}")
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", default="ContactsAddContact")
    parser.add_argument(
        "--agent", type=normalize_executor_name, choices=EXECUTOR_NAMES,
        default=DEFAULT_EXECUTOR,
    )
    parser.add_argument(
        "--runtime", choices=("adaptive", "legacy"), default="adaptive"
    )
    parser.add_argument(
        "--method",
        choices=("cloud_only", "edge_only", "naive_failover", "full"),
        default="full",
    )
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument(
        "--cloud-profile",
        metavar="PROFILE",
        help=(
            "Cloud planner profile from config.yaml, for example gpt4o, "
            "qwen3_14b, or deepseek (default: llm.active_profile)"
        ),
    )
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--max-steps", type=int, default=30)
    parser.add_argument("--console-port", type=int, default=5554)
    parser.add_argument("--grpc-port", type=int, default=8554)
    parser.add_argument("--android-serial")
    parser.add_argument("--adb-path")
    parser.add_argument("--transition-pause", type=float, default=1.0)
    parser.add_argument("--fault-at-action", type=int)
    parser.add_argument("--fault-duration-actions", type=int, default=0)
    parser.add_argument(
        "--fault-after-fact",
        metavar="KEY=VALUE",
        help="Start the outage after a goal fact is confirmed, e.g. wifi=OFF.",
    )
    parser.add_argument(
        "--fault-after-step",
        help="Start the outage after a completed semantic step contains this text.",
    )
    parser.add_argument("--fault-before-cloud-replan", action="store_true")
    parser.add_argument("--ui-perturb-at-action", type=int)
    parser.add_argument(
        "--ui-perturbation", choices=("home", "back"), default="home"
    )
    parser.add_argument("--invalidate-plan-on-perturbation", action="store_true")
    parser.add_argument("--output-dir", default="experiments/android_world")
    parser.add_argument(
        "--perform-emulator-setup",
        action="store_true",
        help="Install and initialize only the apps required by the selected task.",
    )
    parser.add_argument("--list-tasks", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.list_tasks:
        try:
            result = run_one(args)
        except (RuntimeError, ValueError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        return 0 if result.get("success", True) else 1

    started_at = time.time()
    args._started_at = started_at
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    log_path = output_dir / f"{args.task}_seed{args.seed}_{int(started_at)}.log"
    args._log_path = str(log_path.resolve())
    with log_path.open("w", encoding="utf-8") as log_file:
        with redirect_stdout(_Tee(sys.stdout, log_file)), redirect_stderr(
            _Tee(sys.stderr, log_file)
        ):
            try:
                result = run_one(args)
            except (RuntimeError, ValueError) as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 2
    return 0 if result.get("success", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
