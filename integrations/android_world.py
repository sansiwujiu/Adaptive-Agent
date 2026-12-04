"""AndroidWorld adapter for Adaptive-Agent.

The AndroidWorld dependency is optional.  Keeping the import fallback here lets
the rest of Adaptive-Agent (and unit tests) import this module before AndroidWorld is
installed, while using the official base classes whenever it is available.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


try:
    from android_world.agents import base_agent as _base_agent

    AndroidWorldAgentBase = _base_agent.EnvironmentInteractingAgent
    AgentInteractionResult = _base_agent.AgentInteractionResult
    ANDROID_WORLD_AVAILABLE = True
except ImportError:
    ANDROID_WORLD_AVAILABLE = False

    @dataclass
    class AgentInteractionResult:  # type: ignore[no-redef]
        """Small compatibility value used when AndroidWorld is not installed."""

        done: bool
        data: dict[str, Any]

    class AndroidWorldAgentBase:  # type: ignore[no-redef]
        """Import-time fallback matching the part of the official base we use."""

        def __init__(self, env: Any, name: str = "", transition_pause: float = 1.0):
            self.env = env
            self.name = name
            self.transition_pause = transition_pause

        def reset(self, go_home: bool = False) -> None:
            self.env.reset(go_home=go_home)


class AndroidWorldAdapter(AndroidWorldAgentBase):
    """Expose a :class:`agent.device.DeviceAgent` as an AndroidWorld agent.

    The device agent handles planning, observation, and GUI execution through
    ADB. AndroidWorld handles task setup and scoring.
    """

    def __init__(
        self,
        env: Any,
        eco_agent: Any,
        *,
        name: str | None = None,
        transition_pause: float = 1.0,
    ) -> None:
        super().__init__(
            env=env,
            name=name or getattr(eco_agent, "name", "adaptive-agent"),
            transition_pause=transition_pause,
        )
        self.eco_agent = eco_agent
        self.reset_episode_state()

    def reset_episode_state(self) -> None:
        """Clear all per-task state without changing the emulator state."""

        self._step_number = 0
        self._steps: list[str] = []
        self._expectations: list[str] = []
        self._descriptions: list[str] = []
        self._total_tokens = 0
        self._llm_calls = 0
        for attribute in ("before_image", "after_image"):
            if hasattr(self.eco_agent, attribute):
                delattr(self.eco_agent, attribute)

    def reset(self, go_home: bool = False) -> None:
        """Reset both the AndroidWorld environment and the device episode state."""

        super().reset(go_home=go_home)
        self.reset_episode_state()

    def step(self, goal: str) -> AgentInteractionResult:
        """Run one semantic step and return the AndroidWorld result."""

        try:
            (
                self._steps,
                self._expectations,
                self._descriptions,
                self._total_tokens,
                self._llm_calls,
                completion,
            ) = self.eco_agent.step(
                goal,
                self._step_number,
                self._steps,
                self._expectations,
                self._descriptions,
                self._total_tokens,
                self._llm_calls,
            )
        except Exception as exc:  # Keep a benchmark run record instead of losing it.
            return AgentInteractionResult(
                done=True,
                data={
                    "step_number": self._step_number,
                    "error": f"{type(exc).__name__}: {exc}",
                    "agent_completed": None,
                    "ecoagent_completed": None,
                },
            )

        current_step = self._step_number
        self._step_number += 1
        return AgentInteractionResult(
            done=completion is not False,
            data={
                "step_number": current_step,
                "agent_completed": completion,
                "ecoagent_completed": completion,
                "planned_steps": list(self._steps),
                "expectations": list(self._expectations),
                "latest_description": (
                    self._descriptions[-1] if self._descriptions else None
                ),
                "total_tokens": self._total_tokens,
                "llm_calls": self._llm_calls,
            },
        )


EcoAgentAndroidWorldAdapter = AndroidWorldAdapter

