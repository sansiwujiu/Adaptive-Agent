
import subprocess#执行系统命令
import sys#退出程序
import os#设置环境变量
import agent.eco as eco#引入Ecoagent类
import infer#包含Gpt4Wrapper和SLMWrapper类
import time#计算时间
import argparse#解析参数
import json
import random
from config import load_config#加载配置文件

"""防止死循环，设置最大步骤数（所以说就算reflection也会失败）"""
MAX_STEPS = 30


def parse_task_parameters(raw_json, key_value_items=None):
    """Parse task parameters from JSON plus shell-friendly KEY=VALUE items."""
    try:
        parameters = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"--task-params must be a JSON object: {exc}") from exc
    if not isinstance(parameters, dict):
        raise ValueError("--task-params must decode to a JSON object")

    for item in key_value_items or []:
        if "=" not in item:
            raise ValueError(f"--task-param must use KEY=VALUE syntax, got {item!r}")
        key, raw_value = item.split("=", 1)
        key = key.strip()
        if not key:
            raise ValueError("--task-param key cannot be empty")
        raw_value = raw_value.strip()
        try:
            value = json.loads(raw_value)
        except json.JSONDecodeError:
            value = raw_value
        parameters[key] = value
    return parameters

def list_adb_devices():
    """List connected adb devices and return a list of device serials."""
    cmd = ["adb", "devices"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except FileNotFoundError:
        print("Error: 'adb' command not found. Make sure adb is installed and on PATH.", file=sys.stderr)
        return []
    lines = proc.stdout.strip().splitlines()
    devices = []
    for line in lines[1:]:  # skip header
        if line.strip() and "device" in line:
            serial = line.split()[0]
            devices.append(serial)
    return devices

def select_device(devices):
    """Prompt user to select a device from the list."""
    if not devices:
        print("No devices found. Please connect a device and try again.")
        sys.exit(1)
    print("Connected devices:")
    for idx, serial in enumerate(devices):
        print(f"[{idx}] {serial}")
    while True:
        choice = input(f"Select device by number (0-{len(devices)-1}): ")
        if choice.isdigit() and 0 <= int(choice) < len(devices):
            return devices[int(choice)]
        print("Invalid selection. Try again.")

def send_home(selected_device):
    """在开始执行之前，会让手机回到桌面"""
    """Send Home key event to selected device using adb."""
    cmd = ["adb", "-s", selected_device, "shell", "input", "keyevent", "KEYCODE_HOME"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except FileNotFoundError:
        print("Error: 'adb' command not found. Make sure adb is installed and on PATH.", file=sys.stderr)
        return 127
        #127 is a common exit code for "command not found"
    return proc.returncode


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument('--agent', type=str, default='eco_mai-ui', help='Agent to use')
    parser.add_argument(
        '--cloud-profile',
        metavar='PROFILE',
        help=(
            'Cloud planner profile from config.yaml, for example gpt4o, '
            'qwen3_14b, or deepseek (default: llm.active_profile)'
        ),
    )
    parser.add_argument(
        '--runtime',
        choices=('adaptive', 'legacy'),
        default='adaptive',
        help='Use the connectivity-adaptive state machine or the original EcoAgent loop',
    )
    parser.add_argument(
        '--method',
        choices=('cloud_only', 'edge_only', 'naive_failover', 'full'),
        default='full',
        help='Controlled adaptive experiment method (default: full)',
    )
    parser.add_argument(
        '--task-type',
        type=str,
        default='GENERIC',
        help='Stable task label used by the local-planning whitelist',
    )
    parser.add_argument(
        '--task-params',
        type=str,
        default='{}',
        help='JSON object containing required whitelist parameters',
    )
    parser.add_argument(
        '--task-param',
        action='append',
        default=[],
        metavar='KEY=VALUE',
        help='Shell-friendly task parameter; may be repeated and overrides --task-params',
    )
    parser.add_argument(
        '--max-actions',
        type=int,
        default=MAX_STEPS,
        help='Maximum number of atomic GUI actions in adaptive mode',
    )
    parser.add_argument('--seed', type=int, default=0, help='Experiment random seed')
    parser.add_argument(
        '--fault-at-action',
        type=int,
        help='Inject a cloud-planner outage starting at this adaptive action',
    )
    parser.add_argument(
        '--fault-duration-actions',
        type=int,
        default=0,
        help='Number of adaptive actions for which the planner outage remains active',
    )
    parser.add_argument(
        '--fault-after-fact',
        metavar='KEY=VALUE',
        help='Inject the outage after a goal fact is confirmed, e.g. wifi=OFF',
    )
    parser.add_argument(
        '--fault-after-step',
        help='Inject the outage after a completed semantic step contains this text',
    )
    parser.add_argument(
        '--fault-before-cloud-replan',
        action='store_true',
        help='Inject the outage immediately before a cloud repair plan request',
    )
    parser.add_argument(
        '--ui-perturb-at-action',
        type=int,
        help='Inject one reproducible UI perturbation at this adaptive action',
    )
    parser.add_argument(
        '--ui-perturbation',
        choices=('home', 'back'),
        default='home',
        help='UI perturbation to inject',
    )
    parser.add_argument(
        '--invalidate-plan-on-perturbation',
        action='store_true',
        help='Oracle experiment: mark the cached plan invalid when UI perturbation fires',
    )
    args = parser.parse_args()
    random.seed(args.seed)

    # List and select device
    devices = list_adb_devices()
    selected_device = select_device(devices)
    os.environ["ANDROID_SERIAL"] = selected_device

    # Load configuration
    config = load_config('config.yaml')
    config.set_llm_profile(args.cloud_profile)
    model_name = config.get_llm_config().get('model_name', 'gpt-4o')

    # Initialize agent
    # 设备端执行器
    if args.agent == 'eco_ui-tars':
        agent = eco.ECO(infer.Gpt4Wrapper(model_name, config_loader=config), infer.SLMWrapper('ui-tars'), name='eco_ui-tars', config_loader=config)
    elif args.agent == 'eco_showui':
        agent = eco.ECO(infer.Gpt4Wrapper(model_name, config_loader=config), infer.SLMWrapper('showui'), name='eco_showui', config_loader=config)
    elif args.agent == 'eco_qwen3':
        agent = eco.ECO(infer.Gpt4Wrapper(model_name, config_loader=config), infer.SLMWrapper('qwen3'), name='eco_qwen3', config_loader=config)
    elif args.agent == 'eco_os-atlas':
        agent = eco.ECO(infer.Gpt4Wrapper(model_name, config_loader=config), infer.SLMWrapper('os-atlas'), name='eco_os-atlas', config_loader=config)
    elif args.agent == 'eco_mai-ui':
        agent = eco.ECO(infer.Gpt4Wrapper(model_name, config_loader=config), infer.SLMWrapper('mai-ui'), name='eco_mai-ui', config_loader=config)
    else:
        raise ValueError(f"Unsupported agent:{args.agent}")

    # Go back to home screen
    send_home(selected_device)

    # Get user input
    default_goal = "Add a contact named Alice with phone number 1234567890."
    goal = input(f"Please enter your query:") or default_goal

    if args.runtime == 'adaptive':
        task_parameters = parse_task_parameters(args.task_params, args.task_param)
        from adaptive.cli import run_adaptive
        from adaptive.fault_injection import FaultSchedule, UiPerturbationSchedule

        succeeded = run_adaptive(
            agent,
            config,
            goal,
            task_type=args.task_type,
            task_parameters=task_parameters,
            max_actions=args.max_actions,
            method=args.method,
            fault_schedule=FaultSchedule(
                start_action=args.fault_at_action,
                duration_actions=args.fault_duration_actions,
                after_fact=args.fault_after_fact,
                after_step=args.fault_after_step,
                before_cloud_replan=args.fault_before_cloud_replan,
            ),
            ui_perturbation=UiPerturbationSchedule(
                at_action=args.ui_perturb_at_action,
                kind=args.ui_perturbation,
                invalidate_cached_plan=args.invalidate_plan_on_perturbation,
            ),
        )
        sys.exit(0 if succeeded else 2)

    # Initialize variables
    steps = []
    expectations = []
    descriptions = []
    total_tokens = 0
    llm_calls = 0
    prev_time = time.time()

    # Start execution
    for step_n in range(MAX_STEPS):
        steps,expectations,descriptions , total_tokens, llm_calls, result= agent.step(goal, step_n, steps,expectations,descriptions,total_tokens, llm_calls)
        print('Completed step {:d}.'.format(step_n + 1))
        curr_time = time.time()
        loop_time = curr_time - prev_time
        print(f"Took {loop_time:.4f} seconds")
        # Update baseline time
        prev_time = curr_time
        if result is None:
            print('Agent failed to produce an executable plan. Stop running.')
            break
        if result:
            print('Task completed successfully!')
            break
    if result is False:
        print('Reached maximum steps without completing the task.')
