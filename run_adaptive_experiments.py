"""Run a reproducible Adaptive-Agent pilot from a JSON task manifest."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

from agent.naming import DEFAULT_EXECUTOR, EXECUTOR_NAMES, normalize_executor_name
from config import load_config


def _load_tasks(path: Path) -> list[dict[str, Any]]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, list) or not value:
        raise ValueError("task manifest must be a non-empty JSON array")
    required = {"id", "goal", "task_type", "task_params"}
    for index, task in enumerate(value):
        if not isinstance(task, dict) or not required.issubset(task):
            raise ValueError(f"task {index} is missing one of {sorted(required)}")
    return value


def _reset_device(device_index: int) -> None:
    completed = subprocess.run(
        ["adb", "devices"], capture_output=True, text=True, check=False
    )
    devices = [
        line.split("\t", 1)[0]
        for line in completed.stdout.splitlines()
        if "\tdevice" in line
    ]
    if device_index < 0 or device_index >= len(devices):
        raise RuntimeError(f"ADB device index {device_index} is unavailable: {devices}")
    serial = devices[device_index]
    # HOME alone does not always dismiss the notification shade. Collapse system
    # overlays and stop Settings so each manifest task starts independently.
    for adb_args in (
        ["shell", "cmd", "statusbar", "collapse"],
        ["shell", "am", "force-stop", "com.android.settings"],
        ["shell", "input", "keyevent", "KEYCODE_HOME"],
    ):
        subprocess.run(["adb", "-s", serial, *adb_args], check=False)


def _run(args: argparse.Namespace, task: dict[str, Any], seed: int) -> dict[str, Any]:
    run_id = f"{task['id']}_seed{seed}_{int(time.time())}"
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    log_path = output_dir / f"{run_id}.log"
    _reset_device(args.device_index)
    effective_max_actions = int(task.get("max_actions", args.max_actions))
    command = [
        sys.executable,
        "run.py",
        "--agent", args.agent,
        "--runtime", "adaptive",
        "--method", args.method,
        "--cloud-profile", args.cloud_profile,
        "--task-type", str(task["task_type"]),
        "--task-params", json.dumps(task["task_params"], ensure_ascii=False),
        "--max-actions", str(effective_max_actions),
        "--seed", str(seed),
    ]
    if args.fault_duration_actions > 0:
        command += ["--fault-duration-actions", str(args.fault_duration_actions)]
        if args.fault_at_action is not None:
            command += ["--fault-at-action", str(args.fault_at_action)]
        if args.fault_after_fact:
            command += ["--fault-after-fact", args.fault_after_fact]
        if args.fault_after_step:
            command += ["--fault-after-step", args.fault_after_step]
        if args.fault_before_cloud_replan:
            command.append("--fault-before-cloud-replan")
    if args.ui_perturb_at_action is not None:
        command += [
            "--ui-perturb-at-action", str(args.ui_perturb_at_action),
            "--ui-perturbation", args.ui_perturbation,
        ]
        if args.invalidate_plan_on_perturbation:
            command.append("--invalidate-plan-on-perturbation")
    started = time.time()
    command_line = "$ " + subprocess.list2cmdline(command)
    print(command_line, flush=True)
    with log_path.open("w", encoding="utf-8") as log_file:
        log_file.write(command_line + "\n\n")
        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        assert process.stdin is not None
        process.stdin.write(str(args.device_index) + "\n" + str(task["goal"]) + "\n")
        process.stdin.flush()
        process.stdin.close()
        assert process.stdout is not None
        for line in process.stdout:
            print(line, end="", flush=True)
            log_file.write(line)
            log_file.flush()
        return_code = process.wait()
    return {
        "run_id": run_id,
        "task_id": task["id"],
        "goal": task["goal"],
        "seed": seed,
        "method": args.method,
        "success": return_code == 0,
        "return_code": return_code,
        "duration_seconds": round(time.time() - started, 3),
        "max_actions": effective_max_actions,
        "fault_at_action": args.fault_at_action,
        "fault_duration_actions": args.fault_duration_actions,
        "fault_after_fact": args.fault_after_fact,
        "fault_after_step": args.fault_after_step,
        "fault_before_cloud_replan": args.fault_before_cloud_replan,
        "ui_perturb_at_action": args.ui_perturb_at_action,
        "ui_perturbation": args.ui_perturbation if args.ui_perturb_at_action is not None else None,
        "invalidate_plan_on_perturbation": args.invalidate_plan_on_perturbation,
        "log_path": str(log_path.resolve()),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks", default="experiments/pilot_tasks.json")
    parser.add_argument(
        "--task-id",
        action="append",
        default=[],
        help="Run only the named manifest task; may be repeated",
    )
    parser.add_argument("--seeds", nargs="+", type=int, default=[0])
    parser.add_argument(
        "--agent", type=normalize_executor_name, choices=EXECUTOR_NAMES,
        default=DEFAULT_EXECUTOR,
    )
    parser.add_argument(
        "--method",
        choices=("cloud_only", "edge_only", "naive_failover", "full"),
        default="full",
    )
    parser.add_argument("--cloud-profile", default="deepseek")
    parser.add_argument("--max-actions", type=int, default=30)
    parser.add_argument("--device-index", type=int, default=0)
    parser.add_argument("--fault-at-action", type=int)
    parser.add_argument("--fault-duration-actions", type=int, default=0)
    parser.add_argument("--fault-after-fact", metavar="KEY=VALUE")
    parser.add_argument("--fault-after-step")
    parser.add_argument("--fault-before-cloud-replan", action="store_true")
    parser.add_argument("--ui-perturb-at-action", type=int)
    parser.add_argument("--ui-perturbation", choices=("home", "back"), default="home")
    parser.add_argument("--invalidate-plan-on-perturbation", action="store_true")
    parser.add_argument("--output-dir", default="experiments/adaptive_pilot")
    parser.add_argument("--continue-on-failure", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    config = load_config("config.yaml")
    config.set_llm_profile(args.cloud_profile)
    # Fail before launching a benchmark subprocess when a selected cloud
    # profile requires a credential that is absent from this shell.
    config.get_llm_api_key()
    tasks = _load_tasks(Path(args.tasks))
    if args.task_id:
        requested = set(args.task_id)
        tasks = [task for task in tasks if task["id"] in requested]
        missing = requested - {task["id"] for task in tasks}
        if missing:
            raise ValueError(f"Unknown task ids: {sorted(missing)}")
    results: list[dict[str, Any]] = []
    for task in tasks:
        for seed in args.seeds:
            print(f"Running {task['id']} seed={seed} ...", flush=True)
            result = _run(args, task, seed)
            results.append(result)
            print(f"  success={result['success']} log={result['log_path']}")
            if not result["success"] and not args.continue_on_failure:
                break
        if results and not results[-1]["success"] and not args.continue_on_failure:
            break
    summary = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "configuration": vars(args),
        "runs": results,
        "total": len(results),
        "successful": sum(item["success"] for item in results),
    }
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    summary_path = output_dir / f"summary_{int(time.time())}.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Summary: {summary_path.resolve()}")
    return 0 if results and all(item["success"] for item in results) else 2


if __name__ == "__main__":
    raise SystemExit(main())
