import json
import re
import subprocess
import time
from typing import Optional, Tuple

DEFAULT_SCREEN_W, DEFAULT_SCREEN_H = 1080, 2400
SCALE_FACTOR = 999

APP_OPEN_COMMANDS = {
    "settings": "adb shell am start -a android.settings.SETTINGS",
    "chrome": "adb shell monkey -p com.android.chrome -c android.intent.category.LAUNCHER 1",
    "gmail": "adb shell monkey -p com.google.android.gm -c android.intent.category.LAUNCHER 1",
    "photos": "adb shell monkey -p com.google.android.apps.photos -c android.intent.category.LAUNCHER 1",
    "youtube": "adb shell monkey -p com.google.android.youtube -c android.intent.category.LAUNCHER 1",
}


def get_screen_size() -> Tuple[int, int]:
    try:
        proc = subprocess.run(
            ["adb", "shell", "wm", "size"],
            capture_output=True,
            text=True,
            check=False,
        )
        m = re.search(r"Physical size:\s*(\d+)x(\d+)", proc.stdout)
        if m:
            return int(m.group(1)), int(m.group(2))
    except Exception:
        pass
    return DEFAULT_SCREEN_W, DEFAULT_SCREEN_H


def _scale_xy(x: float, y: float) -> Tuple[int, int]:
    w, h = get_screen_size()
    return int(x / SCALE_FACTOR * w), int(y / SCALE_FACTOR * h)


def _clamp(value: int, lower: int, upper: int) -> int:
    return max(lower, min(value, upper))


def _shell_quote(s: str) -> str:
    return "'" + s.replace("'", "'\"'\"'") + "'"


def _adb_text(s: str) -> str:
    return s.replace(" ", "%s")


def _adb_text_argument(s: str) -> str:
    """Encode text for Android's remote shell without local-shell quoting."""
    encoded = _adb_text(s)
    # subprocess receives an argv list, so only the shell used remotely by
    # `adb shell` needs escaping. In particular, protect apostrophes such as
    # the one in "Let's" without injecting POSIX quote fragments into cmd.exe.
    return re.sub(r"([\\'\"&|;<>`$()])", r"\\\1", encoded)


def parse_action_to_adb_argv(action: dict) -> Optional[list[str]]:
    """Return a shell-free argv form for actions containing arbitrary text."""
    if action.get("action") != "type":
        return None
    text = action.get("text", "")
    if text is None:
        return None
    return ["adb", "shell", "input", "text", _adb_text_argument(str(text))]


def extract_tool_call(response: str) -> dict:
    """
    MAI-UI expected output:
    <think>...</think>
    <tool_call>
    {"name":"mobile_use","arguments":{"action":"click","coordinate":[x,y]}}
    </tool_call>
    """
    m = re.search(r"<tool_call>\s*(.*?)\s*</tool_call>", response, re.S | re.I)
    if m:
        raw = m.group(1).strip()
    else:
        start = response.find("{")
        end = response.rfind("}")
        if start == -1 or end == -1 or start >= end:
            raise ValueError("No JSON tool_call found in MAI-UI response")
        raw = response[start:end + 1].strip()

    data = json.loads(raw)
    if "arguments" in data:
        return data["arguments"]
    return data


def parse_action_to_adb(action: dict) -> Optional[str]:
    action_type = action.get("action")

    if action_type == "click":
        x, y = action.get("coordinate", [None, None])
        if x is None or y is None:
            return None
        px, py = _scale_xy(x, y)
        return f"adb shell input tap {px} {py}"

    if action_type == "long_press":
        x, y = action.get("coordinate", [None, None])
        if x is None or y is None:
            return None
        px, py = _scale_xy(x, y)
        return f"adb shell input swipe {px} {py} {px} {py} 800"

    if action_type == "type":
        text = action.get("text", "")
        if text is None:
            return None
        return f"adb shell input text {_shell_quote(_adb_text(text))}"

    if action_type == "swipe":
        direction = (action.get("direction") or "up").lower()
        w, h = get_screen_size()

        if "coordinate" in action:
            x, y = action["coordinate"]
            cx, cy = _scale_xy(x, y)
        else:
            cx, cy = w // 2, h // 2

        delta = min(w, h) // 3
        # Keep gesture endpoints away from screen edges and the navigation
        # gesture area. A model coordinate near an edge plus ``delta`` can
        # otherwise produce an out-of-bounds ADB coordinate (for example,
        # y=2430 on a 1080x2400 display).
        min_x, max_x = int(w * 0.05), int(w * 0.95)
        min_y, max_y = int(h * 0.05), int(h * 0.95)
        cx = _clamp(cx, min_x, max_x)
        cy = _clamp(cy, min_y, max_y)
        if direction == "up":
            start_y = _clamp(cy + delta, min_y, max_y)
            end_y = _clamp(cy - delta, min_y, max_y)
            return f"adb shell input swipe {cx} {start_y} {cx} {end_y} 300"
        if direction == "down":
            start_y = _clamp(cy - delta, min_y, max_y)
            end_y = _clamp(cy + delta, min_y, max_y)
            return f"adb shell input swipe {cx} {start_y} {cx} {end_y} 300"
        if direction == "left":
            start_x = _clamp(cx + delta, min_x, max_x)
            end_x = _clamp(cx - delta, min_x, max_x)
            return f"adb shell input swipe {start_x} {cy} {end_x} {cy} 300"
        if direction == "right":
            start_x = _clamp(cx - delta, min_x, max_x)
            end_x = _clamp(cx + delta, min_x, max_x)
            return f"adb shell input swipe {start_x} {cy} {end_x} {cy} 300"
        return None

    if action_type == "drag":
        x1, y1 = action.get("start_coordinate", [None, None])
        x2, y2 = action.get("end_coordinate", [None, None])
        if None in (x1, y1, x2, y2):
            return None
        px1, py1 = _scale_xy(x1, y1)
        px2, py2 = _scale_xy(x2, y2)
        return f"adb shell input swipe {px1} {py1} {px2} {py2} 500"

    if action_type == "system_button":
        button = (action.get("button") or "").lower()
        mapping = {
            "back": "KEYCODE_BACK",
            "home": "KEYCODE_HOME",
            "menu": "KEYCODE_APP_SWITCH",
            "enter": "KEYCODE_ENTER",
        }
        if button in mapping:
            return f"adb shell input keyevent {mapping[button]}"
        return None

    if action_type == "wait":
        return "WAIT:2"

    if action_type == "terminate":
        return f"TERMINATE:{action.get('status', 'success')}"

    if action_type == "answer":
        return "ANSWER"

    if action_type == "open":
        app = action.get("text", "")
        if not app:
            return None
        normalized = str(app).strip().lower()
        if normalized in APP_OPEN_COMMANDS:
            return APP_OPEN_COMMANDS[normalized]
        # monkey -p accepts an Android package id, never a user-facing label.
        if re.fullmatch(r"[a-zA-Z][\w]*(?:\.[\w]+)+", str(app).strip()):
            return (
                f"adb shell monkey -p {_shell_quote(str(app).strip())} "
                "-c android.intent.category.LAUNCHER 1"
            )
        return None

    return None


def run_from_response(response: str) -> int:
    try:
        action = extract_tool_call(response)
    except Exception as e:
        print(f"[MAI-UI] Failed to parse response: {e}")
        print(response)
        return -1

    argv = parse_action_to_adb_argv(action)
    cmd = parse_action_to_adb(action)
    if cmd is None:
        print(f"[MAI-UI] Unsupported action: {action}")
        return -1

    if cmd.startswith("WAIT:"):
        time.sleep(float(cmd.split(":")[1]))
        return 0

    if cmd.startswith("TERMINATE:"):
        status = cmd.split(":", 1)[1]
        print(f"[MAI-UI] Terminate: {status}")
        return 1 if status == "success" else 0

    if cmd == "ANSWER":
        print(f"[MAI-UI] Answer: {action.get('text', '')}")
        return 1

    print(f"[MAI-UI] Executing: {cmd}")
    if argv:
        subprocess.run(argv, shell=False)
    else:
        subprocess.run(cmd, shell=True)
    return 0
