"""Resolve the shared synchronization credential on both sides."""

import os

SYNC_API_KEY_ENV = "ADAPTIVE_AGENT_SYNC_API_KEY"
_LEGACY_SYNC_API_KEY_ENV = "ECOAGENT_SYNC_API_KEY"


def get_sync_api_key(env_var_name: str | None = SYNC_API_KEY_ENV) -> str | None:
    if env_var_name in (SYNC_API_KEY_ENV, _LEGACY_SYNC_API_KEY_ENV):
        return os.environ.get(SYNC_API_KEY_ENV) or os.environ.get(_LEGACY_SYNC_API_KEY_ENV)
    return os.environ.get(env_var_name) if env_var_name else None
