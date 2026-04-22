"""
config.py
=========
Loads ict_config.yaml and provides typed access to all settings.

Usage:
    from config import load_config, Config
    cfg = load_config()
    provider = cfg.ai.preferred_provider
    api_key = cfg.ai.get_api_key("claude")  # resolves from env, yaml, or ~/.ict_keys
"""

from __future__ import annotations
import os
import sys
from pathlib import Path
from typing import Any, Optional, Dict
from dataclasses import dataclass, asdict

try:
    import yaml
except ImportError:
    print("ERROR: pyyaml not installed. Run: pip install pyyaml")
    sys.exit(1)


# ─────────────────────────────────────────────────────────────────────
# CONFIG LOADER
# ─────────────────────────────────────────────────────────────────────

class DotDict(dict):
    """Dict that supports dot notation access: cfg.ai.preferred_provider"""
    def __getattr__(self, key):
        try:
            val = self[key]
            if isinstance(val, dict):
                return DotDict(val)
            return val
        except KeyError:
            raise AttributeError(f"No attribute '{key}'")

    def __setattr__(self, key, val):
        self[key] = val

    def get_nested(self, path: str, default=None):
        """Get value by dot path: cfg.get_nested('ai.preferred_provider')"""
        keys = path.split(".")
        val = self
        for k in keys:
            if isinstance(val, dict):
                val = val.get(k, default)
                if val is default:
                    return default
            else:
                return default
        return val


def load_config(config_path: str = "ict_config.yaml") -> DotDict:
    """
    Loads ict_config.yaml and returns a DotDict for easy access.
    Falls back to defaults if file missing.
    """
    cfg_file = Path(config_path)
    if not cfg_file.exists():
        print(f"WARNING: {config_path} not found — using minimal defaults")
        return _defaults()

    with open(cfg_file) as f:
        data = yaml.safe_load(f) or {}

    cfg = DotDict(data)
    _resolve_api_keys(cfg)
    return cfg


def _defaults() -> DotDict:
    """Minimal default config when file is missing."""
    return DotDict({
        "ai": {
            "preferred_provider": "claude",
            "anthropic_api_key": None,
            "google_api_key": None,
            "openai_api_key": None,
            "models": {
                "claude": "claude-opus-4-7",
                "gemini": "gemini-2.0-flash-exp",
                "chatgpt": "gpt-4o",
            },
            "max_tokens": 4096,
        },
        "news": {
            "weekly": {"enabled": True, "run_on_mondays": True},
            "daily": {"enabled": True, "run_weekdays_only": True},
            "custom_narrative_file": "custom_narrative.md",
        },
        "paths": {
            "config_dir": ".",
            "logs_dir": "logs",
        },
        "trading": {
            "confidence": {"minimum_to_alert": 65, "high_confidence": 80},
        },
    })


def _resolve_api_keys(cfg: DotDict) -> None:
    """
    Resolve API keys from (in priority):
      1. Environment variables (ANTHROPIC_API_KEY, GOOGLE_API_KEY, etc.)
      2. ~/.ict_keys file (key=value format, never commit to git)
      3. ict_config.yaml (if explicitly set)
    """
    # Load ~/.ict_keys if it exists
    home_keys_path = Path.home() / ".ict_keys"
    home_keys = {}
    if home_keys_path.exists():
        with open(home_keys_path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" in line:
                    k, v = line.split("=", 1)
                    home_keys[k.strip()] = v.strip()

    # Define which env vars map to which config keys
    env_map = {
        "ANTHROPIC_API_KEY": "ai.anthropic_api_key",
        "GOOGLE_API_KEY": "ai.google_api_key",
        "OPENAI_API_KEY": "ai.openai_api_key",
        "COPILOT_API_KEY": "ai.copilot_api_key",
        "COPILOT_ENDPOINT": "ai.copilot_endpoint",
    }

    for env_var, cfg_path in env_map.items():
        # Priority: env var > ~/.ict_keys > yaml config
        value = os.getenv(env_var)
        if not value:
            # Try home_keys (from ~/.ict_keys)
            home_key = env_var.lower()
            if home_key in home_keys:
                value = home_keys[home_key]
        if not value:
            # Try yaml (but only use it if explicitly set, not null)
            yaml_val = cfg.get_nested(cfg_path)
            if yaml_val:
                value = yaml_val

        # Set it in the config
        keys = cfg_path.split(".")
        d = cfg
        for k in keys[:-1]:
            if k not in d:
                d[k] = {}
            d = d[k]
        d[keys[-1]] = value


# ─────────────────────────────────────────────────────────────────────
# HELPER METHODS (monkey-patched onto DotDict)
# ─────────────────────────────────────────────────────────────────────

def get_api_key(self, provider: str) -> Optional[str]:
    """
    Get the API key for a given provider (claude/gemini/chatgpt/copilot).
    Returns None if not set.
    """
    key_map = {
        "claude": "ai.anthropic_api_key",
        "gemini": "ai.google_api_key",
        "chatgpt": "ai.openai_api_key",
        "copilot": "ai.copilot_api_key",
    }
    path = key_map.get(provider)
    if not path:
        raise ValueError(f"Unknown provider: {provider}")
    return self.get_nested(path)


def get_model(self, provider: str) -> str:
    """Get the model name for a given provider."""
    path = f"ai.models.{provider}"
    return self.get_nested(path, f"unknown-{provider}")


# Patch the methods onto DotDict
DotDict.get_api_key = get_api_key
DotDict.get_model = get_model


# ─────────────────────────────────────────────────────────────────────
# CONVENIENCE FUNCTIONS
# ─────────────────────────────────────────────────────────────────────

def check_api_keys(cfg: DotDict) -> Dict[str, bool]:
    """Check which API keys are configured. Returns {provider: has_key}."""
    return {
        "claude": bool(cfg.get_api_key("claude")),
        "gemini": bool(cfg.get_api_key("gemini")),
        "chatgpt": bool(cfg.get_api_key("chatgpt")),
        "copilot": bool(cfg.get_api_key("copilot")),
    }


def validate_api_key(cfg: DotDict, provider: str) -> tuple[bool, str]:
    """
    Validate that an API key is set and return (is_valid, message).
    """
    key = cfg.get_api_key(provider)
    if not key:
        return False, f"{provider} API key not configured"
    if len(key) < 10:
        return False, f"{provider} API key looks invalid (too short)"
    return True, f"{provider} API key configured ✓"
