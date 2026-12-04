"""Configuration loader for Adaptive-Agent.

This module provides utilities to load and manage configuration from config.yaml file.
"""

import os
import yaml
from typing import Any, Dict, Optional


class ConfigLoader:
    """Loads and manages configuration from config.yaml."""

    def __init__(self, config_path: str = "config.yaml"):
        """Initialize config loader.
        
        Args:
            config_path: Path to the config.yaml file. Defaults to "config.yaml" in current directory.
        
        Raises:
            FileNotFoundError: If config file is not found.
            yaml.YAMLError: If config file is not valid YAML.
        """
        if not os.path.exists(config_path):
            raise FileNotFoundError(f"Config file not found: {config_path}")
        
        with open(config_path, 'r', encoding='utf-8') as f:
            self.config = yaml.safe_load(f)
        
        if self.config is None:
            raise ValueError(f"Config file is empty: {config_path}")

        self._llm_profile_override: Optional[str] = None

    def set_llm_profile(self, profile_name: Optional[str]) -> None:
        """Override the configured cloud-planner profile for this process."""
        self._llm_profile_override = profile_name

    def get_llm_config(self, profile_name: Optional[str] = None) -> Dict[str, Any]:
        """Get the selected cloud-planner configuration.

        Both the legacy flat ``llm`` mapping and the profile-based format are
        supported. Selection precedence is: explicit argument/process override,
        ``ADAPTIVE_AGENT_CLOUD_PROFILE``, its legacy equivalent, then
        ``llm.active_profile``.
        """
        llm_config = self.config.get('llm', {})
        profiles = llm_config.get('profiles')
        if not profiles:
            return llm_config

        selected = (
            profile_name
            or self._llm_profile_override
            or os.environ.get('ADAPTIVE_AGENT_CLOUD_PROFILE')
            or os.environ.get('ECOAGENT_CLOUD_PROFILE')
            or llm_config.get('active_profile')
        )
        if not selected:
            raise ValueError("llm.active_profile must be set when llm.profiles is used")
        if selected not in profiles:
            available = ", ".join(sorted(profiles))
            raise ValueError(
                f"Unknown cloud LLM profile {selected!r}. Available profiles: {available}"
            )

        shared = {
            key: value
            for key, value in llm_config.items()
            if key not in {'active_profile', 'profiles'}
        }
        resolved = {**shared, **profiles[selected]}
        resolved['profile_name'] = selected
        return resolved

    def get_slm_config(self) -> Dict[str, Any]:
        """Get SLM (Small Language Model / UI-TARS) configuration."""
        return self.config.get('slm', {})

    def get_vision_config(self) -> Dict[str, Any]:
        """Get vision model configuration."""
        return self.config.get('vision', {})

    def get_m3a_config(self) -> Dict[str, Any]:
        """Get M3A model configuration."""
        return self.config.get('m3a', {})

    def get_mini_planner_config(self) -> Dict[str, Any]:
        """Get the independent local Mini-Planner configuration."""
        return self.config.get('mini_planner', {})

    def get_adaptive_config(self) -> Dict[str, Any]:
        """Get connectivity, persistence, whitelist, and budget settings."""
        return self.config.get('adaptive', {})

    def get_api_key(self, env_var_name: str) -> str:
        """Get API key from environment variable.
        
        Args:
            env_var_name: Name of the environment variable to read from.
        
        Returns:
            The API key value.
        
        Raises:
            RuntimeError: If environment variable is not set.
        """
        api_key = os.environ.get(env_var_name)
        if not api_key:
            raise RuntimeError(f"Environment variable '{env_var_name}' is not set. Please set it before running the agent.")
        return api_key

    def get_llm_api_key(self) -> Optional[str]:
        """Get the selected LLM API key, allowing keyless local endpoints."""
        llm_config = self.get_llm_config()
        if llm_config.get('api_key'):
            return str(llm_config['api_key'])
        env_var = llm_config.get('api_key_env_var')
        api_key = os.environ.get(env_var) if env_var else None
        if api_key:
            return api_key
        if not llm_config.get('api_key_required', True):
            return None
        env_var = env_var or 'OPENAI_API_KEY'
        raise RuntimeError(
            f"Environment variable '{env_var}' is not set. "
            "Please set it before running the agent."
        )

    def get_m3a_api_key(self) -> str:
        """Get M3A API key from environment variable."""
        m3a_config = self.get_m3a_config()
        env_var = m3a_config.get('api_key_env_var', 'MODELSCOPE_TOKEN')
        return self.get_api_key(env_var)


def load_config(config_path: str = "config.yaml") -> ConfigLoader:
    """Load configuration from config.yaml.
    
    Args:
        config_path: Path to the config.yaml file.
    
    Returns:
        ConfigLoader instance.
    """
    return ConfigLoader(config_path)
