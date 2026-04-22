"""
tests/test_news_fetcher.py
==========================
Tests for news_fetcher.py that run WITHOUT calling any AI provider.
Covers: load_prompt_file, load_narrative, build_prompt, parse_response,
        validate_weekly, validate_daily, merge_contexts, CALLERS dict,
        and the --dry-run CLI path.

No API keys required.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent.parent))
from tests.conftest import sample_ai_weekly_response, sample_ai_daily_response

import news_fetcher as nf

PROJECT_ROOT = Path(__file__).parent.parent
ET = ZoneInfo("America/New_York")


# ─────────────────────────────────────────────────────────────────────────────
# Prompt file loading
# ─────────────────────────────────────────────────────────────────────────────

class TestLoadPromptFile:
    def test_weekly_prompt_loads(self):
        cfg = nf.load_prompt_file(PROJECT_ROOT / "news_prompt_weekly.json")
        assert "system_prompt" in cfg
        assert "search_plan" in cfg
        assert "output_schema" in cfg

    def test_daily_prompt_loads(self):
        cfg = nf.load_prompt_file(PROJECT_ROOT / "news_prompt_daily.json")
        assert "system_prompt" in cfg
        assert "search_plan" in cfg
        assert "output_schema" in cfg

    def test_weekly_has_required_search_steps(self):
        cfg = nf.load_prompt_file(PROJECT_ROOT / "news_prompt_weekly.json")
        assert len(cfg["search_plan"]) >= 4
        goals = [s["goal"] for s in cfg["search_plan"]]
        assert any("earnings" in g.lower() for g in goals)
        assert any("fomc" in g.lower() or "federal" in g.lower() for g in goals)

    def test_daily_has_required_search_steps(self):
        cfg = nf.load_prompt_file(PROJECT_ROOT / "news_prompt_daily.json")
        goals = [s["goal"] for s in cfg["search_plan"]]
        assert any("premarket" in g.lower() or "futures" in g.lower() for g in goals)
        assert any("vix" in g.lower() or "volatility" in g.lower() for g in goals)

    def test_missing_file_raises(self):
        try:
            nf.load_prompt_file(Path("/no/such/file.json"))
            assert False, "Expected FileNotFoundError"
        except FileNotFoundError:
            pass

    def test_weekly_output_schema_has_earnings(self):
        cfg = nf.load_prompt_file(PROJECT_ROOT / "news_prompt_weekly.json")
        schema = cfg["output_schema"]
        assert "earnings_week_full" in schema

    def test_daily_output_schema_has_premarket(self):
        cfg = nf.load_prompt_file(PROJECT_ROOT / "news_prompt_daily.json")
        schema = cfg["output_schema"]
        assert "premarket" in schema


# ─────────────────────────────────────────────────────────────────────────────
# Narrative loading
# ─────────────────────────────────────────────────────────────────────────────

class TestLoadNarrative:
    def test_empty_file_returns_empty_string(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "custom_narrative.md"
            f.write_text("# Comment line\n## Section\n<!-- html comment -->")
            # Patch NARRATIVE_FILE temporarily
            orig = nf.NARRATIVE_FILE
            nf.NARRATIVE_FILE = f
            try:
                result = nf.load_narrative()
                assert result == ""
            finally:
                nf.NARRATIVE_FILE = orig

    def test_real_content_is_returned(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "custom_narrative.md"
            f.write_text("# Header\n## Section\nI am bullish today.")
            orig = nf.NARRATIVE_FILE
            nf.NARRATIVE_FILE = f
            try:
                result = nf.load_narrative()
                assert "bullish" in result
            finally:
                nf.NARRATIVE_FILE = orig

    def test_missing_file_returns_empty_string(self):
        orig = nf.NARRATIVE_FILE
        nf.NARRATIVE_FILE = Path("/no/such/file.md")
        try:
            result = nf.load_narrative()
            assert result == ""
        finally:
            nf.NARRATIVE_FILE = orig


# ─────────────────────────────────────────────────────────────────────────────
# Prompt building
# ─────────────────────────────────────────────────────────────────────────────

class TestBuildPrompt:
    def _weekly_cfg(self):
        return nf.load_prompt_file(PROJECT_ROOT / "news_prompt_weekly.json")

    def _daily_cfg(self):
        return nf.load_prompt_file(PROJECT_ROOT / "news_prompt_daily.json")

    def test_weekly_returns_two_strings(self):
        system, user = nf.build_prompt(self._weekly_cfg())
        assert isinstance(system, str) and len(system) > 10
        assert isinstance(user, str) and len(user) > 50

    def test_daily_returns_two_strings(self):
        system, user = nf.build_prompt(self._daily_cfg())
        assert isinstance(system, str) and len(system) > 10
        assert isinstance(user, str) and len(user) > 50

    def test_weekly_prompt_contains_today_date(self):
        _, user = nf.build_prompt(self._weekly_cfg())
        today = datetime.now(ET).strftime("%Y")  # at least the year
        assert today in user

    def test_daily_prompt_contains_search_steps(self):
        _, user = nf.build_prompt(self._daily_cfg())
        assert "Step 1" in user or "Search:" in user

    def test_narrative_injected_when_present(self):
        _, user = nf.build_prompt(self._daily_cfg(), narrative="I am bearish today.")
        assert "bearish today" in user

    def test_no_unreplaced_placeholders(self):
        for prompt_file in ("news_prompt_weekly.json", "news_prompt_daily.json"):
            cfg = nf.load_prompt_file(PROJECT_ROOT / prompt_file)
            _, user = nf.build_prompt(cfg, narrative="Test narrative.")
            # No double-brace placeholders should remain
            assert "{{" not in user, f"Unreplaced placeholder in {prompt_file}"

    def test_weekly_prompt_no_narrative_slot(self):
        cfg = nf.load_prompt_file(PROJECT_ROOT / "news_prompt_weekly.json")
        _, user = nf.build_prompt(cfg)
        # Weekly prompt doesn't have custom_narrative block
        assert "{{CUSTOM_NARRATIVE}}" not in user


# ─────────────────────────────────────────────────────────────────────────────
# Response parsing
# ─────────────────────────────────────────────────────────────────────────────

class TestParseResponse:
    def test_raw_json(self):
        raw = '{"macro_bias": "bullish", "tags": ["earnings_week"]}'
        result = nf.parse_response(raw)
        assert result["macro_bias"] == "bullish"

    def test_fenced_json(self):
        raw = '```json\n{"macro_bias": "neutral"}\n```'
        result = nf.parse_response(raw)
        assert result["macro_bias"] == "neutral"

    def test_json_embedded_in_prose(self):
        raw = 'Here is my analysis:\n{"macro_bias":"risk_off"}\nEnd.'
        result = nf.parse_response(raw)
        assert result["macro_bias"] == "risk_off"

    def test_invalid_raises_valueerror(self):
        try:
            nf.parse_response("This is not JSON at all.")
            assert False, "Expected ValueError"
        except ValueError:
            pass

    def test_empty_object(self):
        result = nf.parse_response("{}")
        assert result == {}

    def test_nested_json(self):
        raw = '{"premarket": {"NQ_pct_change": "+0.5"}, "vix": {"level": 17.4}}'
        result = nf.parse_response(raw)
        assert result["premarket"]["NQ_pct_change"] == "+0.5"
        assert result["vix"]["level"] == 17.4


# ─────────────────────────────────────────────────────────────────────────────
# Validation — weekly
# ─────────────────────────────────────────────────────────────────────────────

class TestValidateWeekly:
    def test_valid_input_passes_through(self):
        raw = sample_ai_weekly_response()
        result = nf.validate_weekly(raw)
        assert "date" in result
        assert "earnings_week_full" in result
        assert "fomc_dates_this_month" in result

    def test_date_is_today(self):
        raw = sample_ai_weekly_response()
        raw["date"] = "2020-01-01"  # wrong date
        result = nf.validate_weekly(raw)
        today = datetime.now(ET).strftime("%Y-%m-%d")
        assert result["date"] == today

    def test_tickers_uppercased(self):
        raw = sample_ai_weekly_response()
        raw["high_impact_earnings"] = ["aapl", "msft", "nvda"]
        result = nf.validate_weekly(raw)
        assert result["high_impact_earnings"] == ["AAPL", "MSFT", "NVDA"]

    def test_fetched_by_set(self):
        raw = sample_ai_weekly_response()
        raw["_provider"] = "gemini"
        result = nf.validate_weekly(raw)
        assert result["fetched_by"] == "gemini"

    def test_empty_input_gives_defaults(self):
        result = nf.validate_weekly({})
        assert result["earnings_week_full"] == {}
        assert result["high_impact_earnings"] == []
        assert result["geopolitical_themes"] == []

    def test_fetched_at_is_iso_string(self):
        result = nf.validate_weekly(sample_ai_weekly_response())
        datetime.fromisoformat(result["fetched_at"])  # should not raise


# ─────────────────────────────────────────────────────────────────────────────
# Validation — daily
# ─────────────────────────────────────────────────────────────────────────────

class TestValidateDaily:
    def test_valid_input_passes_through(self):
        raw = sample_ai_daily_response()
        result = nf.validate_daily(raw)
        assert result["macro_bias"] == "bullish"
        assert "premarket" in result

    def test_unknown_tags_removed(self):
        raw = sample_ai_daily_response()
        raw["tags"] = ["earnings_week", "HALLUCINATED_TAG", "tech_leading"]
        result = nf.validate_daily(raw)
        assert "HALLUCINATED_TAG" not in result["tags"]
        assert "earnings_week" in result["tags"]
        assert "tech_leading" in result["tags"]

    def test_invalid_macro_bias_becomes_neutral(self):
        raw = sample_ai_daily_response()
        raw["macro_bias"] = "very_confused"
        result = nf.validate_daily(raw)
        assert result["macro_bias"] == "neutral"

    def test_valid_bias_values(self):
        for bias in ("risk_on", "risk_off", "neutral", "bullish", "bearish"):
            raw = sample_ai_daily_response()
            raw["macro_bias"] = bias
            result = nf.validate_daily(raw)
            assert result["macro_bias"] == bias

    def test_tickers_uppercased(self):
        raw = sample_ai_daily_response()
        raw["earnings_today"] = ["nflx"]
        raw["earnings_after_close"] = ["tsla"]
        result = nf.validate_daily(raw)
        assert "NFLX" in result["earnings_today"]
        assert "TSLA" in result["earnings_after_close"]

    def test_date_always_today(self):
        raw = sample_ai_daily_response()
        raw["date"] = "1999-01-01"
        result = nf.validate_daily(raw)
        today = datetime.now(ET).strftime("%Y-%m-%d")
        assert result["date"] == today

    def test_available_tags_reference_present(self):
        result = nf.validate_daily(sample_ai_daily_response())
        assert "available_tags_reference" in result
        assert len(result["available_tags_reference"]) > 5

    def test_string_tags_field_coerced_to_list(self):
        raw = sample_ai_daily_response()
        raw["tags"] = "earnings_week"  # AI returned a string, not a list
        result = nf.validate_daily(raw)
        assert isinstance(result["tags"], list)

    def test_empty_input_gives_defaults(self):
        result = nf.validate_daily({})
        assert result["macro_bias"] == "neutral"
        assert result["tags"] == []
        assert result["earnings_today"] == []


# ─────────────────────────────────────────────────────────────────────────────
# merge_contexts
# ─────────────────────────────────────────────────────────────────────────────

class TestMergeContexts:
    def _write_weekly(self, tmp: Path, data: dict) -> None:
        orig = nf.WEEKLY_OUT
        nf.WEEKLY_OUT = tmp / "weekly_context.json"
        nf.WEEKLY_OUT.write_text(json.dumps(data))
        return orig

    def test_merge_note_when_no_weekly_file(self):
        orig = nf.WEEKLY_OUT
        nf.WEEKLY_OUT = Path("/nonexistent/weekly.json")
        try:
            daily = nf.validate_daily(sample_ai_daily_response())
            merged = nf.merge_contexts(daily)
            assert "_merge_note" in merged
        finally:
            nf.WEEKLY_OUT = orig

    def test_daily_wins_on_key_conflict(self):
        from tests.conftest import sample_weekly_context_dict
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            orig = nf.WEEKLY_OUT
            nf.WEEKLY_OUT = tmp_path / "weekly_context.json"
            weekly = sample_weekly_context_dict()
            weekly["macro_bias"] = "bearish"  # weekly says bearish
            nf.WEEKLY_OUT.write_text(json.dumps(weekly))
            try:
                daily = nf.validate_daily(sample_ai_daily_response())
                daily["macro_bias"] = "bullish"  # daily says bullish
                merged = nf.merge_contexts(daily)
                assert merged["macro_bias"] == "bullish"  # daily wins
            finally:
                nf.WEEKLY_OUT = orig

    def test_fomc_tag_added_from_weekly(self):
        from tests.conftest import sample_weekly_context_dict
        with tempfile.TemporaryDirectory() as tmp:
            orig = nf.WEEKLY_OUT
            nf.WEEKLY_OUT = Path(tmp) / "weekly_context.json"
            weekly = sample_weekly_context_dict()
            weekly["fomc_dates_this_month"] = {"meeting_dates": ["2026-04-28"]}
            nf.WEEKLY_OUT.write_text(json.dumps(weekly))
            try:
                daily = nf.validate_daily(sample_ai_daily_response())
                daily["tags"] = []
                merged = nf.merge_contexts(daily)
                assert "fomc_week" in merged["tags"]
            finally:
                nf.WEEKLY_OUT = orig

    def test_earnings_week_tag_added_from_weekly(self):
        from tests.conftest import sample_weekly_context_dict
        with tempfile.TemporaryDirectory() as tmp:
            orig = nf.WEEKLY_OUT
            nf.WEEKLY_OUT = Path(tmp) / "weekly_context.json"
            nf.WEEKLY_OUT.write_text(json.dumps(sample_weekly_context_dict()))
            try:
                daily = nf.validate_daily(sample_ai_daily_response())
                daily["tags"] = []
                merged = nf.merge_contexts(daily)
                assert "earnings_week" in merged["tags"]
            finally:
                nf.WEEKLY_OUT = orig

    def test_merged_at_field_present(self):
        from tests.conftest import sample_weekly_context_dict
        with tempfile.TemporaryDirectory() as tmp:
            orig = nf.WEEKLY_OUT
            nf.WEEKLY_OUT = Path(tmp) / "weekly_context.json"
            nf.WEEKLY_OUT.write_text(json.dumps(sample_weekly_context_dict()))
            try:
                merged = nf.merge_contexts(nf.validate_daily(sample_ai_daily_response()))
                assert "merged_at" in merged
            finally:
                nf.WEEKLY_OUT = orig


# ─────────────────────────────────────────────────────────────────────────────
# CALLERS dict
# ─────────────────────────────────────────────────────────────────────────────

class TestCallersRegistry:
    def test_all_four_providers_registered(self):
        for p in ("claude", "gemini", "chatgpt", "copilot"):
            assert p in nf.CALLERS, f"Provider '{p}' missing from CALLERS"

    def test_callers_are_callable(self):
        for p, fn in nf.CALLERS.items():
            assert callable(fn), f"CALLERS['{p}'] is not callable"


# ─────────────────────────────────────────────────────────────────────────────
# CLI dry-run (subprocess — no AI call)
# ─────────────────────────────────────────────────────────────────────────────

class TestCLIDryRun:
    def _run(self, *extra_args):
        import subprocess
        cmd = [sys.executable, str(PROJECT_ROOT / "news_fetcher.py")] + list(extra_args)
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30,
                              cwd=str(PROJECT_ROOT))

    def test_weekly_dry_run_exits_zero(self):
        r = self._run("--weekly", "--dry-run")
        assert r.returncode == 0, r.stderr[:200]

    def test_daily_dry_run_exits_zero(self):
        r = self._run("--daily", "--dry-run")
        assert r.returncode == 0, r.stderr[:200]

    def test_weekly_dry_run_shows_system_prompt(self):
        r = self._run("--weekly", "--dry-run")
        assert "SYSTEM" in r.stdout or "system" in r.stdout.lower()

    def test_daily_dry_run_shows_system_prompt(self):
        r = self._run("--daily", "--dry-run")
        assert "SYSTEM" in r.stdout or "system" in r.stdout.lower()

    def test_no_mode_flag_exits_nonzero(self):
        r = self._run("--dry-run")  # missing --weekly or --daily
        assert r.returncode != 0

    def test_invalid_provider_exits_nonzero(self):
        r = self._run("--daily", "--dry-run", "--provider", "invalid_provider")
        assert r.returncode != 0

    def test_daily_dry_run_does_not_write_files(self):
        """Dry-run must not create daily_context.json."""
        daily_out = PROJECT_ROOT / "daily_context_test_tmp.json"
        orig_out = nf.DAILY_OUT
        # We can't easily redirect the output path in subprocess, so just
        # confirm the existing path was NOT modified by checking mtime.
        before = PROJECT_ROOT / "daily_context.json"
        mtime_before = before.stat().st_mtime if before.exists() else None
        self._run("--daily", "--dry-run")
        mtime_after = before.stat().st_mtime if before.exists() else None
        assert mtime_before == mtime_after, "dry-run must not write daily_context.json"


# ─────────────────────────────────────────────────────────────────────────────
# Standalone runner
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parent))
    from run_all import run_class
    for cls in (TestLoadPromptFile, TestLoadNarrative, TestBuildPrompt,
                TestParseResponse, TestValidateWeekly, TestValidateDaily,
                TestMergeContexts, TestCallersRegistry, TestCLIDryRun):
        run_class(cls)
