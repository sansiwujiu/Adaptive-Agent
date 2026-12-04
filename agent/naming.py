"""Executor names shared by the command-line entry points."""

EXECUTOR_NAMES = ("mai-ui", "os-atlas", "qwen3", "showui", "ui-tars")
DEFAULT_EXECUTOR = "mai-ui"


def normalize_executor_name(name: str) -> str:
    """Accept the executor names used by older scripts."""
    return name.removeprefix("eco_")
