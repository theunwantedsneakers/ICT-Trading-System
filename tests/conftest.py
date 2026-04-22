"""
tests/conftest.py
=================
Shared fixtures for the ICT trading system test suite.
Imported automatically by pytest and by tests/run_all.py.
"""

from __future__ import annotations

import json
import sys
import os
import random
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

# ── make the project root importable ──────────────────────────────────────
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

ET = ZoneInfo("America/New_York")

# ─────────────────────────────────────────────────────────────────────────────
# SYNTHETIC CANDLE FACTORIES
# ─────────────────────────────────────────────────────────────────────────────

def make_candles(
    n: int = 400,
    start_price: float = 19_500,
    drift: float = 1.2,
    noise: float = 4.0,
    seed: int = 42,
    start_dt: datetime | None = None,
) -> list:
    """Return a list of Candle objects spanning RTH sessions."""
    from ict_engine import Candle

    random.seed(seed)
    base = start_dt or datetime(2026, 3, 9, 9, 30, tzinfo=ET)
    candles = []
    price = start_price

    for i in range(n):
        day = i // 78
        bar = i % 78
        ts = base + timedelta(days=day, minutes=5 * bar)

        # skip weekends
        while ts.weekday() >= 5:
            ts += timedelta(days=1)

        move = drift + random.gauss(0, noise)
        if random.random() < 0.05:
            move *= random.uniform(3, 5)

        o = price
        c = o + move
        h = max(o, c) + abs(random.gauss(0, 1))
        l = min(o, c) - abs(random.gauss(0, 1))

        h_et = ts.hour
        if h_et in (9, 10) or h_et in (15, 16):
            vol = random.randint(6_000, 14_000)
        elif h_et in (12, 13):
            vol = random.randint(400, 1_500)
        else:
            vol = random.randint(2_000, 6_000)

        candles.append(
            Candle(ts, round(o, 2), round(h, 2), round(l, 2), round(c, 2), vol)
        )
        price = c

    return candles


def make_trending_candles(n: int = 800, seed: int = 7) -> list:
    """Strong up-trend — ensures bullish HTF structure for setup tests."""
    return make_candles(n, start_price=19_500, drift=2.0, noise=3.0, seed=seed)


def sample_ict_config() -> dict:
    """Load the real ict_config_v2.json from the project root."""
    from ict_engine import load_config
    return load_config(str(PROJECT_ROOT / "ict_config_v2.json"))


def sample_daily_context_dict(date_str: str | None = None) -> dict:
    """Minimal valid daily_context dict for DailyContext.load() tests."""
    return {
        "date": date_str or "2026-04-21",
        "macro_bias": "neutral",
        "tags": ["earnings_week"],
        "earnings_today": [],
        "earnings_after_close": ["TSLA"],
        "events": [],
        "geopolitical": [],
        "sector_themes": {"tech": "leading"},
        "notes": "Test context",
        "available_tags_reference": ["earnings_week", "fomc_week"],
    }


def sample_weekly_context_dict() -> dict:
    """Minimal valid weekly_context dict."""
    return {
        "date": "2026-04-21",
        "week_of": "2026-04-21",
        "earnings_week_full": {
            "monday": ["GS"],
            "tuesday": ["IBM"],
            "wednesday": [],
            "thursday": ["MSFT", "AAPL"],
            "friday": [],
            "after_close": ["TSLA", "NFLX"],
        },
        "high_impact_earnings": ["AAPL", "MSFT"],
        "fomc_dates_this_month": {"meeting_dates": ["2026-04-28", "2026-04-29"]},
        "fed_speakers": [],
        "economic_calendar_week": [],
        "sector_themes_week": {"tech": "bullish", "energy": "neutral"},
        "rotation_thesis": "Tech leading on earnings.",
        "geopolitical_themes": ["US-China talks ongoing"],
        "macro_risks": ["Yield curve still inverted"],
        "key_structural_levels": {
            "NQ": {"support_1": 19_400, "resistance_1": 19_800},
        },
        "chart_patterns": [],
        "sources": ["https://example.com"],
        "fetched_at": "2026-04-21T08:00:00-04:00",
        "fetched_by": "claude",
    }


def sample_ai_weekly_response() -> dict:
    """Simulated raw AI output for the weekly prompt — no real AI needed."""
    d = sample_weekly_context_dict()
    d["_provider"] = "mock"
    return d


def sample_ai_daily_response() -> dict:
    """Simulated raw AI output for the daily prompt — no real AI needed."""
    return {
        "_provider": "mock",
        "macro_bias": "bullish",
        "tags": ["earnings_week", "tech_leading"],
        "earnings_today": ["nflx"],
        "earnings_after_close": ["TSLA"],
        "events": [{"time": "10:00", "name": "ISM PMI", "tier": 2}],
        "geopolitical": ["Trade talks ongoing"],
        "sector_momentum": {"tech": "leading", "energy": "lagging"},
        "vix": {"level": 17.4, "regime": "normal", "put_call_ratio": 1.1},
        "premarket": {
            "NQ_pct_change": "+0.45",
            "ES_pct_change": "+0.31",
            "YM_pct_change": "+0.18",
            "direction": "up",
        },
        "key_levels_today": {
            "NQ": {"support_1": 19_400, "resistance_1": 19_700},
        },
        "today_earnings_reports": {
            "before_open": {"tickers": [], "impact_on_nq": "neutral"},
            "after_close": {"tickers": ["TSLA"], "likely_impact": "NQ sensitive"},
        },
        "setup_ideas": [],
        "risk_warnings": ["Fed speaker 14:00 ET"],
        "notes": "Tech earnings week. NQ leading.",
        "custom_narrative_applied": False,
        "sources": ["https://marketwatch.com"],
    }
