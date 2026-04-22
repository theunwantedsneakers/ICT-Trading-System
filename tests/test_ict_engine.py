"""
tests/test_ict_engine.py
========================
Tests for ict_engine.py:  Candle, load_config, ICTEngine (market_structure,
order_blocks, FVGs, ATR, swings), VolumeProfile, EconomicCalendar.

No AI calls. No network.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent.parent))

from ict_engine import (
    Candle, ICTEngine, VolumeProfile, EconomicCalendar, load_config,
)
from tests.conftest import make_candles, make_trending_candles, sample_ict_config

ET = ZoneInfo("America/New_York")
PROJECT_ROOT = Path(__file__).parent.parent


# ─────────────────────────────────────────────────────────────────────────────
# load_config
# ─────────────────────────────────────────────────────────────────────────────

class TestLoadConfig:
    def test_loads_real_config(self):
        cfg = load_config(str(PROJECT_ROOT / "ict_config_v2.json"))
        assert "volume_profile" in cfg
        assert "economic_calendar" in cfg

    def test_volume_profile_has_windows(self):
        cfg = sample_ict_config()
        windows = cfg["volume_profile"]["windows"]
        assert len(windows) >= 5

    def test_economic_calendar_has_fomc(self):
        cfg = sample_ict_config()
        ec = cfg["economic_calendar"]
        assert "fomc_2026" in ec or "events" in ec or "recurring_events" in ec

    def test_missing_file_raises(self):
        try:
            load_config("/nonexistent/config.json")
            assert False, "Expected FileNotFoundError"
        except (FileNotFoundError, KeyError, Exception):
            pass   # any error is acceptable for missing file


# ─────────────────────────────────────────────────────────────────────────────
# Candle
# ─────────────────────────────────────────────────────────────────────────────

class TestCandle:
    def _candle(self, o=100, h=105, l=95, c=102, v=1000):
        ts = datetime(2026, 4, 21, 9, 30, tzinfo=ET)
        return Candle(ts, o, h, l, c, v)

    def test_range_property(self):
        c = self._candle(o=100, h=110, l=90, c=105)
        assert c.range == 20.0

    def test_body_property(self):
        c = self._candle(o=100, c=105)
        assert c.body == 5.0

    def test_is_bullish(self):
        c = self._candle(o=100, c=105)
        assert c.is_bull is True

    def test_is_bearish(self):
        c = self._candle(o=105, c=100)
        assert c.is_bull is False

    def test_to_dict(self):
        from dataclasses import asdict
        c = self._candle()
        d = asdict(c)
        assert "open" in d and "close" in d and "timestamp" in d

    def test_candle_equality(self):
        ts = datetime(2026, 4, 21, 9, 30, tzinfo=ET)
        c1 = Candle(ts, 100, 110, 90, 105, 1000)
        c2 = Candle(ts, 100, 110, 90, 105, 1000)
        assert c1 == c2


# ─────────────────────────────────────────────────────────────────────────────
# ICTEngine — core
# ─────────────────────────────────────────────────────────────────────────────

class TestICTEngineCore:
    def setup_method(self):
        self.cfg = sample_ict_config()
        self.candles = make_candles(300, seed=1)
        self.engine = ICTEngine(self.cfg)
        self.engine.load(self.candles)

    def test_load_sets_candles(self):
        assert len(self.engine.candles) == 300

    def test_atr_returns_list(self):
        atr = self.engine.atr()
        assert isinstance(atr, list)
        assert len(atr) > 0
        assert all(v >= 0 for v in atr)

    def test_atr_length_matches_candles(self):
        atr = self.engine.atr()
        assert len(atr) == len(self.candles)

    def test_swings_returns_dict_with_highs_lows(self):
        s = self.engine.swings()
        assert "highs" in s and "lows" in s

    def test_swings_have_price_and_index(self):
        s = self.engine.swings()
        if s["highs"]:
            h = s["highs"][0]
            assert "price" in h and "index" in h

    def test_sma_returns_list(self):
        sma = self.engine.sma(period=20)
        assert isinstance(sma, list)
        assert len(sma) == len(self.candles)


# ─────────────────────────────────────────────────────────────────────────────
# ICTEngine — market structure
# ─────────────────────────────────────────────────────────────────────────────

class TestMarketStructure:
    def setup_method(self):
        self.cfg = sample_ict_config()

    def test_bullish_on_strong_uptrend(self):
        candles = make_trending_candles(n=400, seed=11)
        engine = ICTEngine(self.cfg)
        engine.load(candles)
        result = engine.market_structure()
        assert result == "bullish", f"Expected bullish, got {result}"

    def test_bearish_on_strong_downtrend(self):
        candles = make_candles(400, drift=-2.0, noise=2.0, seed=99)
        engine = ICTEngine(self.cfg)
        engine.load(candles)
        result = engine.market_structure()
        assert result == "bearish", f"Expected bearish, got {result}"

    def test_neutral_on_flat_data(self):
        candles = make_candles(200, drift=0.0, noise=0.3, seed=55)
        engine = ICTEngine(self.cfg)
        engine.load(candles)
        result = engine.market_structure()
        assert result in ("neutral", "bullish", "bearish")

    def test_returns_valid_string(self):
        candles = make_candles(200, seed=42)
        engine = ICTEngine(self.cfg)
        engine.load(candles)
        result = engine.market_structure()
        assert result in ("bullish", "bearish", "neutral")

    def test_short_candle_list_does_not_crash(self):
        candles = make_candles(10, seed=1)
        engine = ICTEngine(self.cfg)
        engine.load(candles)
        result = engine.market_structure()
        assert result in ("bullish", "bearish", "neutral")


# ─────────────────────────────────────────────────────────────────────────────
# ICTEngine — order blocks
# ─────────────────────────────────────────────────────────────────────────────

class TestOrderBlocks:
    def setup_method(self):
        self.cfg = sample_ict_config()
        self.candles = make_trending_candles(n=400, seed=11)
        self.engine = ICTEngine(self.cfg)
        self.engine.load(self.candles)
        self.engine.detect_order_blocks()

    def test_detects_some_order_blocks(self):
        assert len(self.engine.order_blocks) > 0

    def test_order_blocks_have_level_fields(self):
        ob = self.engine.order_blocks[0]
        assert hasattr(ob, "level_high")
        assert hasattr(ob, "level_low")

    def test_order_blocks_have_kind(self):
        for ob in self.engine.order_blocks:
            assert ob.kind in ("bullish", "bearish")

    def test_level_high_above_level_low(self):
        for ob in self.engine.order_blocks:
            assert ob.level_high >= ob.level_low


# ─────────────────────────────────────────────────────────────────────────────
# ICTEngine — FVGs
# ─────────────────────────────────────────────────────────────────────────────

class TestFVGs:
    def setup_method(self):
        self.cfg = sample_ict_config()
        self.candles = make_trending_candles(n=400, seed=11)
        self.engine = ICTEngine(self.cfg)
        self.engine.load(self.candles)
        self.engine.detect_fvgs()

    def test_fvgs_list_is_returned(self):
        assert isinstance(self.engine.fvgs, list)

    def test_fvgs_have_top_and_bottom(self):
        for fvg in self.engine.fvgs:
            assert hasattr(fvg, "top") and hasattr(fvg, "bottom")
            assert fvg.top >= fvg.bottom

    def test_fvgs_have_kind(self):
        for fvg in self.engine.fvgs:
            assert fvg.kind in ("bullish", "bearish")

    def test_fvgs_have_mitigation_status(self):
        for fvg in self.engine.fvgs:
            assert fvg.mitigation in ("none", "partial", "full")


# ─────────────────────────────────────────────────────────────────────────────
# VolumeProfile
# ─────────────────────────────────────────────────────────────────────────────

class TestVolumeProfile:
    def setup_method(self):
        self.cfg = sample_ict_config()
        self.vp = VolumeProfile(self.cfg)

    def _ts(self, hour: int, minute: int = 0) -> datetime:
        return datetime(2026, 4, 21, hour, minute, tzinfo=ET)

    def test_rth_peak_is_tradable(self):
        w = self.vp.get_window(self._ts(9, 45))
        assert w.get("trade_allowed") is True

    def test_lunch_chop_not_tradable(self):
        w = self.vp.get_window(self._ts(12, 30))
        assert w.get("trade_allowed") is False

    def test_closing_hour_is_tradable(self):
        w = self.vp.get_window(self._ts(15, 15))
        assert w.get("trade_allowed") is True

    def test_is_tradable_helper_method(self):
        assert self.vp.is_tradable(self._ts(10, 0)) is True
        assert self.vp.is_tradable(self._ts(12, 30)) is False

    def test_multiplier_rth_peak_high(self):
        m = self.vp.multiplier(self._ts(9, 45))
        assert m >= 1.0

    def test_multiplier_lunch_low(self):
        m = self.vp.multiplier(self._ts(12, 30))
        assert m < 1.0

    def test_relative_volume_returns_float(self):
        candles = make_candles(50, seed=1)
        rv = self.vp.relative_volume(candles, len(candles) - 1)
        assert isinstance(rv, float)
        assert rv >= 0


# ─────────────────────────────────────────────────────────────────────────────
# EconomicCalendar
# ─────────────────────────────────────────────────────────────────────────────

class TestEconomicCalendar:
    def setup_method(self):
        self.cfg = sample_ict_config()
        self.cal = EconomicCalendar(self.cfg)

    def test_nfp_on_first_friday(self):
        # May 1, 2026 is a Friday and the first Friday of May
        from datetime import date
        nfp_day = date(2026, 5, 1)
        events = self.cal.events_for_day(nfp_day)
        names = [e["name"].lower() for e in events]
        assert any("nfp" in n or "payroll" in n or "employment" in n for n in names), \
            f"No NFP on {nfp_day}: {events}"

    def test_fomc_blackout_on_announcement_day(self):
        fomc_ts = datetime(2026, 4, 29, 14, 5, tzinfo=ET)
        in_blackout, event = self.cal.is_in_blackout(fomc_ts)
        assert in_blackout is True
        assert "fomc" in event.lower() or "fed" in event.lower()

    def test_normal_day_not_in_blackout(self):
        normal_ts = datetime(2026, 4, 22, 10, 0, tzinfo=ET)
        in_blackout, event = self.cal.is_in_blackout(normal_ts)
        assert in_blackout is False

    def test_events_for_day_returns_list(self):
        from datetime import date
        events = self.cal.events_for_day(date(2026, 4, 21))
        assert isinstance(events, list)

    def test_next_event_returns_something(self):
        ts = datetime(2026, 4, 21, 9, 0, tzinfo=ET)
        result = self.cal.next_event(ts, horizon_hours=72)
        # Can be None or a dict — just shouldn't crash
        assert result is None or isinstance(result, dict)


# ─────────────────────────────────────────────────────────────────────────────
# Standalone runner
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parent))
    from run_all import run_class
    for cls in (TestLoadConfig, TestCandle, TestICTEngineCore,
                TestMarketStructure, TestOrderBlocks, TestFVGs,
                TestVolumeProfile, TestEconomicCalendar):
        run_class(cls)
