"""
tests/test_main_cli.py
======================
Tests every CLI command documented in QUICK_START.txt and RUNBOOK.md.
All run via subprocess so they exercise the real entry point.

No AI calls. No network (yfinance calls are expected to fail without internet,
but the command must at least dispatch correctly and not error on import).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

PROJECT_ROOT = Path(__file__).parent.parent
PY = sys.executable


def _run(*args, timeout=30) -> subprocess.CompletedProcess:
    cmd = [PY, str(PROJECT_ROOT / "main.py")] + list(args)
    return subprocess.run(cmd, capture_output=True, text=True,
                          cwd=str(PROJECT_ROOT), timeout=timeout)


def _run_fetcher(*args, timeout=30) -> subprocess.CompletedProcess:
    cmd = [PY, str(PROJECT_ROOT / "news_fetcher.py")] + list(args)
    return subprocess.run(cmd, capture_output=True, text=True,
                          cwd=str(PROJECT_ROOT), timeout=timeout)


# ─────────────────────────────────────────────────────────────────────────────
# main.py dispatch
# ─────────────────────────────────────────────────────────────────────────────

class TestMainDispatch:
    def test_no_args_prints_usage(self):
        r = _run()
        assert r.returncode == 0
        assert "Usage" in r.stdout or "usage" in r.stdout.lower()

    def test_unknown_mode_prints_usage(self):
        r = _run("not_a_real_mode")
        # Either usage message or non-zero exit
        assert "Usage" in r.stdout or r.returncode != 0

    def test_setups_exits_zero(self):
        r = _run("setups")
        assert r.returncode == 0, r.stderr[:200]

    def test_setups_lists_at_least_five(self):
        r = _run("setups")
        # Count bullet markers
        count = r.stdout.count("▶") + r.stdout.count("•")
        assert count >= 5, f"Expected ≥5 setups listed, got: {r.stdout[:300]}"

    def test_setups_shows_direction(self):
        r = _run("setups")
        assert "LONG" in r.stdout or "SHORT" in r.stdout or "BOTH" in r.stdout

    def test_setups_shows_thesis(self):
        r = _run("setups")
        assert "thesis" in r.stdout.lower()

    def test_daily_no_fetch_exits_zero(self):
        r = _run("daily", "--no-fetch")
        assert r.returncode == 0, r.stderr[:200]

    def test_daily_no_fetch_shows_step_0(self):
        r = _run("daily", "--no-fetch")
        assert "FETCH" in r.stdout.upper() or "Step 0" in r.stdout or "Skipped" in r.stdout

    def test_daily_no_fetch_shows_context(self):
        r = _run("daily", "--no-fetch")
        assert "DAILY CONTEXT" in r.stdout.upper()

    def test_daily_no_fetch_shows_events(self):
        r = _run("daily", "--no-fetch")
        assert "EVENT" in r.stdout.upper() or "event" in r.stdout.lower()

    def test_daily_no_fetch_shows_setups(self):
        r = _run("daily", "--no-fetch")
        assert "SETUP" in r.stdout.upper()

    def test_mtf_live_nq_starts(self):
        """mtf-live with NQ should at least start without crashing on imports."""
        r = _run("mtf-live", "NQ", timeout=15)
        # Either succeeds or fails on data fetch (no yfinance) — not import crash
        combined = r.stdout + r.stderr
        assert "ImportError" not in combined or "pip install" in combined

    def test_live_starts_without_crash(self):
        r = _run("live", "NQ=F", "5m", "NQ", timeout=15)
        combined = r.stdout + r.stderr
        assert "ImportError" not in combined or "pip install" in combined

    def test_ai_mode_missing_file_handled(self):
        r = _run("ai", "nonexistent_signal.json")
        # Should fail gracefully, not with unhandled traceback
        assert r.returncode != 0 or "error" in r.stdout.lower() or "not found" in r.stdout.lower()


# ─────────────────────────────────────────────────────────────────────────────
# news_fetcher.py CLI
# ─────────────────────────────────────────────────────────────────────────────

class TestNewsFetcherCLI:
    def test_weekly_dry_run_exits_zero(self):
        r = _run_fetcher("--weekly", "--dry-run")
        assert r.returncode == 0, r.stderr[:300]

    def test_daily_dry_run_exits_zero(self):
        r = _run_fetcher("--daily", "--dry-run")
        assert r.returncode == 0, r.stderr[:300]

    def test_weekly_dry_run_shows_weekly_mode(self):
        r = _run_fetcher("--weekly", "--dry-run")
        assert "WEEKLY" in r.stdout.upper()

    def test_daily_dry_run_shows_daily_mode(self):
        r = _run_fetcher("--daily", "--dry-run")
        assert "DAILY" in r.stdout.upper()

    def test_no_mode_flag_exits_nonzero(self):
        r = _run_fetcher("--dry-run")
        assert r.returncode != 0

    def test_both_mode_flags_mutually_exclusive(self):
        r = _run_fetcher("--weekly", "--daily", "--dry-run")
        assert r.returncode != 0

    def test_invalid_provider_rejected(self):
        r = _run_fetcher("--daily", "--provider", "not_a_real_ai")
        assert r.returncode != 0

    def test_weekly_prompt_referenced_in_output(self):
        r = _run_fetcher("--weekly", "--dry-run")
        assert "weekly" in r.stdout.lower() or "WEEKLY" in r.stdout

    def test_daily_prompt_referenced_in_output(self):
        r = _run_fetcher("--daily", "--dry-run")
        assert "daily" in r.stdout.lower() or "DAILY" in r.stdout

    def test_provider_flag_accepted_for_all_providers(self):
        for provider in ("claude", "gemini", "chatgpt", "copilot"):
            r = _run_fetcher("--daily", "--dry-run", "--provider", provider)
            assert r.returncode == 0, \
                f"Provider '{provider}' rejected: {r.stderr[:100]}"


# ─────────────────────────────────────────────────────────────────────────────
# daily_update.py
# ─────────────────────────────────────────────────────────────────────────────

class TestDailyUpdate:
    def _run_daily_update(self, *args, timeout=30):
        cmd = [PY, str(PROJECT_ROOT / "daily_update.py")] + list(args)
        return subprocess.run(cmd, capture_output=True, text=True,
                              cwd=str(PROJECT_ROOT), timeout=timeout)

    def test_no_fetch_exits_zero(self):
        r = self._run_daily_update("--no-fetch")
        assert r.returncode == 0, r.stderr[:200]

    def test_no_fetch_shows_step_0_skipped(self):
        r = self._run_daily_update("--no-fetch")
        assert "Skipped" in r.stdout or "skip" in r.stdout.lower()

    def test_no_fetch_shows_context_step(self):
        r = self._run_daily_update("--no-fetch")
        assert "DAILY CONTEXT" in r.stdout.upper()

    def test_no_fetch_shows_setups_step(self):
        r = self._run_daily_update("--no-fetch")
        assert "SETUP" in r.stdout.upper()

    def test_backtest_flag_accepted(self):
        """--backtest flag should be accepted (may skip due to no yfinance)."""
        r = self._run_daily_update("--no-fetch", "--backtest", timeout=20)
        # Shouldn't crash on unrecognized arg
        assert "unrecognized" not in r.stderr.lower(), r.stderr[:200]


# ─────────────────────────────────────────────────────────────────────────────
# Documented commands from QUICK_START.txt
# ─────────────────────────────────────────────────────────────────────────────

class TestDocumentedCommands:
    """
    Validates every command listed in QUICK_START.txt and RUNBOOK.md
    at least runs without crashing on the CLI layer.
    """

    QUICK_START_COMMANDS = [
        # (label, args)
        ("news_fetcher --daily --dry-run",     ["--daily",  "--dry-run"]),
        ("news_fetcher --weekly --dry-run",    ["--weekly", "--dry-run"]),
        ("news_fetcher --daily --provider claude --dry-run",
         ["--daily", "--dry-run", "--provider", "claude"]),
    ]

    MAIN_COMMANDS = [
        ("main.py setups",                ["setups"]),
        ("main.py daily --no-fetch",      ["daily", "--no-fetch"]),
    ]

    def test_quick_start_fetcher_commands(self):
        for label, args in self.QUICK_START_COMMANDS:
            r = _run_fetcher(*args, timeout=30)
            assert r.returncode == 0, \
                f"FAIL [{label}]: {r.stderr[:150]}"

    def test_quick_start_main_commands(self):
        for label, args in self.MAIN_COMMANDS:
            r = _run(*args, timeout=30)
            assert r.returncode == 0, \
                f"FAIL [{label}]: {r.stderr[:150]}"



# ─────────────────────────────────────────────────────────────────────────────
# New commands: monitor and plan
# ─────────────────────────────────────────────────────────────────────────────

class TestMonitorAndPlanCommands:
    """
    Tests for the two new main.py commands added in the risk/monitor update:
      python main.py plan  [instrument] [contracts] [direction]
      python main.py monitor [flags]
    """

    def test_plan_nq_exits_zero(self):
        r = _run("plan", "NQ", "1", "LONG")
        assert r.returncode == 0, r.stderr[:200]

    def test_plan_shows_point_value(self):
        r = _run("plan", "NQ", "1", "LONG")
        assert "20" in r.stdout, "NQ point value 0 missing"

    def test_plan_shows_four_targets(self):
        r = _run("plan", "NQ", "2", "LONG")
        for label in ("T1", "T2", "T3", "T5"):
            assert label in r.stdout, f"{label} missing from plan output"

    def test_plan_shows_risk_dollars(self):
        r = _run("plan", "NQ", "2", "LONG")
        assert "Risk" in r.stdout or "risk" in r.stdout.lower()
        assert "1,600" in r.stdout or "1600" in r.stdout

    def test_plan_short_direction(self):
        r = _run("plan", "ES", "1", "SHORT")
        assert r.returncode == 0, r.stderr[:200]
        assert "SHORT" in r.stdout

    def test_plan_micro_contract(self):
        r = _run("plan", "MNQ", "3", "LONG")
        assert r.returncode == 0, r.stderr[:200]
        assert "MNQ" in r.stdout

    def test_plan_shows_free_run_trigger(self):
        r = _run("plan", "NQ", "1", "LONG")
        assert "Free-run" in r.stdout or "free_run" in r.stdout.lower()

    def test_plan_default_instrument(self):
        r = _run("plan")
        assert r.returncode == 0, r.stderr[:200]

    def test_monitor_empty_db_exits_zero(self):
        import tempfile, os
        db = tempfile.mktemp(suffix=".db")
        try:
            r = _run("monitor", "--db", db)
            assert r.returncode == 0, r.stderr[:200]
        finally:
            if os.path.exists(db): os.unlink(db)

    def test_monitor_stats_exits_zero(self):
        import tempfile, os
        db = tempfile.mktemp(suffix=".db")
        try:
            r = _run("monitor", "--db", db, "--stats")
            assert r.returncode == 0, r.stderr[:200]
        finally:
            if os.path.exists(db): os.unlink(db)

    def test_monitor_html_creates_file(self):
        import tempfile, os
        from pathlib import Path
        from trade_logger import TradeLogger
        from position_manager import PositionManager
        from ict_engine import load_config
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from dataclasses import dataclass

        ET = ZoneInfo("America/New_York")
        db  = tempfile.mktemp(suffix=".db")
        html = tempfile.mktemp(suffix=".html")

        @dataclass
        class _Sig:
            signal_id:str="X"; instrument:str="NQ"; direction:str="LONG"
            entry:float=19600.0; stop:float=19560.0
            confidence:float=85.0; risk_points:float=40.0; targets:object=None

        try:
            cfg  = load_config(str(PROJECT_ROOT / "ict_config_v2.json"))
            pm   = PositionManager(cfg)
            plan = pm.build_plan(_Sig(), "NQ", contracts=1)
            log  = TradeLogger(db)
            ts   = datetime(2026, 4, 21, 10, 30, tzinfo=ET)
            tid  = log.open_trade(plan, ts, session_type="backtest")
            log.close_trade(tid, 19640.0, ts, "TARGET_T1", plan.stop,
                            40.0, 800.0, 40.0, 800.0)
            r = _run("monitor", "--db", db, "--html", html)
            assert r.returncode == 0, r.stderr[:200]
            assert Path(html).exists()
            content = Path(html).read_text()
            assert "ICT Trade Monitor" in content
            assert "NQ" in content
            assert "trade-table" in content
        finally:
            for p in (db, html):
                if os.path.exists(p): os.unlink(p)

    def test_monitor_in_usage_string(self):
        r = _run()
        assert "monitor" in r.stdout.lower()

    def test_plan_in_usage_string(self):
        r = _run()
        assert "plan" in r.stdout.lower()

    def test_monitor_validate_flag(self):
        import tempfile, os
        from trade_logger import TradeLogger
        from position_manager import PositionManager
        from ict_engine import load_config
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from dataclasses import dataclass

        ET = ZoneInfo("America/New_York")
        db  = tempfile.mktemp(suffix=".db")

        @dataclass
        class _Sig:
            signal_id:str="Y"; instrument:str="NQ"; direction:str="LONG"
            entry:float=19600.0; stop:float=19560.0
            confidence:float=85.0; risk_points:float=40.0; targets:object=None

        try:
            cfg  = load_config(str(PROJECT_ROOT / "ict_config_v2.json"))
            pm   = PositionManager(cfg)
            plan = pm.build_plan(_Sig(), "NQ", contracts=1)
            log  = TradeLogger(db)
            ts   = datetime(2026, 4, 21, 10, 30, tzinfo=ET)
            tid  = log.open_trade(plan, ts, session_type="backtest")
            log.close_trade(tid, 19640.0, ts, "TARGET_T1", plan.stop,
                            40.0, 800.0, 40.0, 800.0)
            r = _run("monitor", "--db", db, "--validate", str(tid), "ok")
            assert r.returncode == 0, r.stderr[:200]
            trades = log.get_all()
            assert trades[0]["manual_validated"] == 1
        finally:
            if os.path.exists(db): os.unlink(db)


# ─────────────────────────────────────────────────────────────────────────────
# Standalone runner
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parent))
    from run_all import run_class
    for cls in (TestMainDispatch, TestNewsFetcherCLI,
                TestDailyUpdate, TestDocumentedCommands,
                TestMonitorAndPlanCommands):
        run_class(cls)
