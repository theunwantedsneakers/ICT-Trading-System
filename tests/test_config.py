"""
tests/test_config.py
====================
Tests for config.py:  load_config, API key resolution, dot-notation access,
validate_api_key, check_api_keys.

All tests run WITHOUT calling any AI. No API keys needed.
"""

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from config import DotDict, load_config, check_api_keys, validate_api_key


# ─────────────────────────────────────────────────────────────────────────────
# helpers
# ─────────────────────────────────────────────────────────────────────────────

def _write_yaml(tmp: Path, content: str) -> Path:
    p = tmp / "ict_config.yaml"
    p.write_text(content)
    return p


# ─────────────────────────────────────────────────────────────────────────────
# DotDict
# ─────────────────────────────────────────────────────────────────────────────

class TestDotDict:
    def test_dot_access(self):
        d = DotDict({"a": {"b": "hello"}})
        assert d.a.b == "hello"

    def test_missing_attr_raises(self):
        d = DotDict({"x": 1})
        try:
            _ = d.missing
            assert False, "expected AttributeError"
        except AttributeError:
            pass

    def test_set_attr(self):
        d = DotDict({})
        d.foo = "bar"
        assert d["foo"] == "bar"

    def test_get_nested(self):
        d = DotDict({"ai": {"preferred_provider": "claude"}})
        assert d.get_nested("ai.preferred_provider") == "claude"

    def test_get_nested_missing_returns_default(self):
        d = DotDict({"ai": {}})
        assert d.get_nested("ai.missing_key", "default_val") == "default_val"

    def test_get_nested_deep(self):
        d = DotDict({"a": {"b": {"c": 42}}})
        assert d.get_nested("a.b.c") == 42


# ─────────────────────────────────────────────────────────────────────────────
# load_config
# ─────────────────────────────────────────────────────────────────────────────

class TestLoadConfig:
    def test_loads_real_yaml(self):
        cfg_path = Path(__file__).parent.parent / "ict_config.yaml"
        cfg = load_config(str(cfg_path))
        assert cfg.ai.preferred_provider in ("claude", "gemini", "chatgpt", "copilot")

    def test_returns_dotdict(self):
        cfg_path = Path(__file__).parent.parent / "ict_config.yaml"
        cfg = load_config(str(cfg_path))
        assert isinstance(cfg, DotDict)

    def test_fallback_when_file_missing(self):
        cfg = load_config("/nonexistent/path/ict_config.yaml")
        # Should not crash — returns defaults
        assert isinstance(cfg, DotDict)
        assert cfg.ai.preferred_provider == "claude"

    def test_nested_news_section(self):
        cfg_path = Path(__file__).parent.parent / "ict_config.yaml"
        cfg = load_config(str(cfg_path))
        assert cfg.news.daily.enabled in (True, False)
        assert cfg.news.weekly.enabled in (True, False)

    def test_trading_confidence_section(self):
        cfg_path = Path(__file__).parent.parent / "ict_config.yaml"
        cfg = load_config(str(cfg_path))
        assert isinstance(cfg.trading.confidence.minimum_to_alert, int)

    def test_yaml_with_explicit_provider(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _write_yaml(Path(tmp), "ai:\n  preferred_provider: gemini\n")
            cfg = load_config(str(p))
            assert cfg.ai.preferred_provider == "gemini"


# ─────────────────────────────────────────────────────────────────────────────
# API key resolution
# ─────────────────────────────────────────────────────────────────────────────

class TestApiKeyResolution:
    def test_get_api_key_from_env(self, monkeypatch=None):
        """API key is read from environment variable."""
        old = os.environ.get("ANTHROPIC_API_KEY")
        os.environ["ANTHROPIC_API_KEY"] = "sk-ant-test-key"
        try:
            cfg_path = Path(__file__).parent.parent / "ict_config.yaml"
            cfg = load_config(str(cfg_path))
            assert cfg.get_api_key("claude") == "sk-ant-test-key"
        finally:
            if old is None:
                os.environ.pop("ANTHROPIC_API_KEY", None)
            else:
                os.environ["ANTHROPIC_API_KEY"] = old

    def test_get_api_key_returns_none_when_not_set(self):
        old = os.environ.pop("ANTHROPIC_API_KEY", None)
        try:
            cfg = load_config("/nonexistent.yaml")
            result = cfg.get_api_key("claude")
            # Might be None or might come from ~/.ict_keys — just not crash
            assert result is None or isinstance(result, str)
        finally:
            if old:
                os.environ["ANTHROPIC_API_KEY"] = old

    def test_get_model(self):
        cfg_path = Path(__file__).parent.parent / "ict_config.yaml"
        cfg = load_config(str(cfg_path))
        model = cfg.get_model("claude")
        assert isinstance(model, str)
        assert len(model) > 3

    def test_unknown_provider_raises(self):
        cfg = load_config("/nonexistent.yaml")
        try:
            cfg.get_api_key("unknown_provider")
            assert False, "Expected ValueError"
        except ValueError:
            pass


# ─────────────────────────────────────────────────────────────────────────────
# check_api_keys / validate_api_key
# ─────────────────────────────────────────────────────────────────────────────

class TestValidation:
    def test_check_api_keys_returns_all_providers(self):
        cfg_path = Path(__file__).parent.parent / "ict_config.yaml"
        cfg = load_config(str(cfg_path))
        result = check_api_keys(cfg)
        for provider in ("claude", "gemini", "chatgpt", "copilot"):
            assert provider in result
            assert isinstance(result[provider], bool)

    def test_validate_api_key_with_env_key(self):
        old = os.environ.get("ANTHROPIC_API_KEY")
        os.environ["ANTHROPIC_API_KEY"] = "sk-ant-valid-looking-key"
        try:
            cfg = load_config(str(Path(__file__).parent.parent / "ict_config.yaml"))
            is_valid, msg = validate_api_key(cfg, "claude")
            assert is_valid is True
            assert "✓" in msg
        finally:
            if old is None:
                os.environ.pop("ANTHROPIC_API_KEY", None)
            else:
                os.environ["ANTHROPIC_API_KEY"] = old

    def test_validate_api_key_when_missing(self):
        old = os.environ.pop("ANTHROPIC_API_KEY", None)
        try:
            cfg = load_config("/nonexistent.yaml")
            is_valid, msg = validate_api_key(cfg, "claude")
            # Either not valid, or came from ~/.ict_keys
            assert isinstance(is_valid, bool)
            assert isinstance(msg, str)
        finally:
            if old:
                os.environ["ANTHROPIC_API_KEY"] = old


# ─────────────────────────────────────────────────────────────────────────────
# Runner (when executed directly)
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    from tests.run_all import run_class
    run_class(TestDotDict)
    run_class(TestLoadConfig)
    run_class(TestApiKeyResolution)
    run_class(TestValidation)
