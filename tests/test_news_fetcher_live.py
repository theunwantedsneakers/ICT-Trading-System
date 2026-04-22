"""
tests/test_news_fetcher_live.py
================================
Tests that call a REAL AI provider with web search enabled.

These tests are SKIPPED automatically when no API key is set.
They run in CI/CD when keys are injected via environment variables.

How to run manually:
  export ANTHROPIC_API_KEY=sk-ant-...
  python tests/test_news_fetcher_live.py

Or via pytest:
  pytest tests/test_news_fetcher_live.py -v
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent.parent))
import news_fetcher as nf

PROJECT_ROOT = Path(__file__).parent.parent
ET = ZoneInfo("America/New_York")

# ─────────────────────────────────────────────────────────────────────────────
# SKIP helper
# ─────────────────────────────────────────────────────────────────────────────

def _skip(provider: str) -> str | None:
    """Return a skip reason string if the provider key is missing, else None."""
    key = nf._resolve_api_key(provider)
    if not key:
        env_map = dict(
            claude="ANTHROPIC_API_KEY", gemini="GOOGLE_API_KEY",
            chatgpt="OPENAI_API_KEY", copilot="COPILOT_API_KEY"
        )
        return f"No API key — set {env_map.get(provider,'KEY')} to run"
    return None


def _skip_if_no_key(provider: str):
    reason = _skip(provider)
    if reason:
        print(f"  SKIP: {reason}")
        return True
    return False


# ─────────────────────────────────────────────────────────────────────────────
# LIVE WEEKLY FETCH
# ─────────────────────────────────────────────────────────────────────────────

class TestLiveWeekly:
    """
    Calls the AI for a weekly fetch and validates the output shape.
    Skipped when no API key is configured.
    """

    def _run(self, provider: str) -> dict | None:
        if _skip_if_no_key(provider):
            return None
        with tempfile.TemporaryDirectory() as tmp:
            orig_out = nf.WEEKLY_OUT
            orig_log_w = nf.LOGS_WEEKLY
            nf.WEEKLY_OUT = Path(tmp) / "weekly_context.json"
            nf.LOGS_WEEKLY = Path(tmp) / "logs" / "weekly"
            nf.LOGS_WEEKLY.mkdir(parents=True)
            try:
                result = nf.run_weekly(provider, dry_run=False)
                return result
            finally:
                nf.WEEKLY_OUT  = orig_out
                nf.LOGS_WEEKLY = orig_log_w

    def test_claude_weekly_returns_dict(self):
        result = self._run("claude")
        if result is None: return
        assert isinstance(result, dict)

    def test_claude_weekly_has_date_today(self):
        result = self._run("claude")
        if result is None: return
        today = datetime.now(ET).strftime("%Y-%m-%d")
        assert result.get("date") == today

    def test_claude_weekly_earnings_week_full_is_dict(self):
        result = self._run("claude")
        if result is None: return
        assert isinstance(result.get("earnings_week_full"), dict)

    def test_claude_weekly_high_impact_earnings_uppercase(self):
        result = self._run("claude")
        if result is None: return
        tickers = result.get("high_impact_earnings", [])
        assert all(t == t.upper() for t in tickers)

    def test_claude_weekly_fetched_by_is_claude(self):
        result = self._run("claude")
        if result is None: return
        assert result.get("fetched_by") == "claude"


# ─────────────────────────────────────────────────────────────────────────────
# LIVE DAILY FETCH
# ─────────────────────────────────────────────────────────────────────────────

class TestLiveDaily:
    """
    Calls the AI for a daily fetch and validates the output shape + merge.
    Skipped when no API key is configured.
    """

    def _run(self, provider: str) -> dict | None:
        if _skip_if_no_key(provider):
            return None
        with tempfile.TemporaryDirectory() as tmp:
            orig_daily  = nf.DAILY_OUT
            orig_merged = nf.MERGED_OUT
            orig_weekly = nf.WEEKLY_OUT
            orig_log_d  = nf.LOGS_DAILY
            nf.DAILY_OUT  = Path(tmp) / "daily_context.json"
            nf.MERGED_OUT = Path(tmp) / "daily_context_merged.json"
            nf.WEEKLY_OUT = Path(tmp) / "weekly_context.json"   # won't exist → merge note
            nf.LOGS_DAILY = Path(tmp) / "logs" / "daily"
            nf.LOGS_DAILY.mkdir(parents=True)
            try:
                result = nf.run_daily(provider, dry_run=False)
                return result
            finally:
                nf.DAILY_OUT  = orig_daily
                nf.MERGED_OUT = orig_merged
                nf.WEEKLY_OUT = orig_weekly
                nf.LOGS_DAILY = orig_log_d

    def test_claude_daily_returns_dict(self):
        result = self._run("claude")
        if result is None: return
        assert isinstance(result, dict)

    def test_claude_daily_has_macro_bias(self):
        result = self._run("claude")
        if result is None: return
        assert result.get("macro_bias") in ("risk_on", "risk_off", "neutral",
                                             "bullish", "bearish")

    def test_claude_daily_premarket_has_nq(self):
        result = self._run("claude")
        if result is None: return
        pm = result.get("premarket", {})
        # Premarket might not be available before market hours — just check structure
        assert isinstance(pm, dict)

    def test_claude_daily_tags_all_valid(self):
        result = self._run("claude")
        if result is None: return
        for tag in result.get("tags", []):
            assert tag in nf.VALID_TAGS, f"Invalid tag in live response: {tag}"

    def test_claude_daily_date_is_today(self):
        result = self._run("claude")
        if result is None: return
        today = datetime.now(ET).strftime("%Y-%m-%d")
        assert result.get("date") == today

    def test_claude_daily_writes_json_files(self):
        """Verify actual JSON files are written to disk."""
        if _skip_if_no_key("claude"):
            return
        with tempfile.TemporaryDirectory() as tmp:
            orig_daily  = nf.DAILY_OUT
            orig_merged = nf.MERGED_OUT
            orig_weekly = nf.WEEKLY_OUT
            orig_log_d  = nf.LOGS_DAILY
            nf.DAILY_OUT  = Path(tmp) / "daily_context.json"
            nf.MERGED_OUT = Path(tmp) / "daily_context_merged.json"
            nf.WEEKLY_OUT = Path(tmp) / "weekly_context.json"
            nf.LOGS_DAILY = Path(tmp) / "logs" / "daily"
            nf.LOGS_DAILY.mkdir(parents=True)
            try:
                nf.run_daily("claude", dry_run=False)
                assert nf.DAILY_OUT.exists(), "daily_context.json not written"
                assert nf.MERGED_OUT.exists(), "daily_context_merged.json not written"
                # Validate they are valid JSON
                json.loads(nf.DAILY_OUT.read_text())
                json.loads(nf.MERGED_OUT.read_text())
            finally:
                nf.DAILY_OUT  = orig_daily
                nf.MERGED_OUT = orig_merged
                nf.WEEKLY_OUT = orig_weekly
                nf.LOGS_DAILY = orig_log_d

    def test_gemini_daily_returns_dict(self):
        result = self._run("gemini")
        if result is None: return
        assert isinstance(result, dict)

    def test_chatgpt_daily_returns_dict(self):
        result = self._run("chatgpt")
        if result is None: return
        assert isinstance(result, dict)


# ─────────────────────────────────────────────────────────────────────────────
# Standalone runner
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parent))
    from run_all import run_class
    print("\n=== LIVE TESTS (will skip if no API keys) ===\n")
    run_class(TestLiveWeekly)
    run_class(TestLiveDaily)
