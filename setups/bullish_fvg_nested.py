"""
setups/bullish_fvg_nested.py
============================
LONG setup: 5m bullish FVG nested inside an H1 bullish FVG.

The thesis: a 5m FVG by itself is noise. A 5m FVG that sits inside an H1 FVG
is institutional buying defending a level. Adding HTF alignment (1h and 4h
bullish) and majority NQ/ES/YM confluence makes this a high-probability entry.
"""

from __future__ import annotations
from typing import Optional, TYPE_CHECKING
from setups.base import BaseSetup

if TYPE_CHECKING:
    from mtf_engine import MultiTimeframeAnalysis
    from correlation import CorrelationReport
    from context import DailyContext
    from ict_engine import TradingSignal


class BullishFVGNested(BaseSetup):
    name = "Bullish FVG Nested in H1 FVG"
    description = "5m bullish FVG inside an H1 bullish FVG with HTF bias confirming."
    direction = "LONG"
    timeframe = "5m"
    htf_required = "1h"

    metadata = {
        "thesis": (
            "Multi-TF confluence: H1 bullish FVG marks an institutional zone. "
            "When 5m price retraces and prints its own bullish FVG inside that "
            "H1 zone, it confirms intraday buyers are defending the higher-TF "
            "imbalance. Entry on the 5m FVG, stop below the H1 FVG bottom."
        ),
        "time_windows": ["rth_open_peak", "morning_session", "afternoon_session"],
        "preferred_instruments": ["NQ", "ES", "YM"],
        "correlation_requirement": "majority_aligned",
        "context_required": [],
        "context_avoid": ["fomc_week"],
        "skip_if_earnings_for": [],
        "min_relative_volume": 0.8,
        "skip_in_news_blackout": True,
        "author": "system",
        "added_date": "2026-04-20",
        "tags": ["fvg", "mtf", "trend-following"],
    }

    def detect(self, mtf, correlation, context, instrument):
        ltf = mtf.engine_for("5m")
        htf = mtf.engine_for("1h")
        if not ltf or not htf:
            return None

        # 1. HTF must be bullish
        if mtf.structure("1h") != "bullish":
            return None

        # 2. Correlation check (if available)
        if correlation and not correlation.majority_aligned("LONG"):
            return None

        # 3. Find a bullish H1 FVG that's still open
        last_price = ltf.candles[-1].close
        atr = ltf.atr()[-1]

        for h1_fvg in htf.fvgs:
            if h1_fvg.kind != "bullish" or h1_fvg.mitigation == "full":
                continue
            # Price must be inside or just below the H1 FVG
            if not (h1_fvg.bottom - atr <= last_price <= h1_fvg.top + atr):
                continue

            # 4. Find a 5m bullish FVG nested inside the H1 zone
            for fvg in ltf.fvgs[-20:]:  # only check recent ones
                if fvg.kind != "bullish" or fvg.mitigation == "full":
                    continue
                if not (h1_fvg.bottom <= fvg.bottom <= h1_fvg.top):
                    continue

                entry = fvg.bottom
                stop = h1_fvg.bottom - atr
                if entry - stop < atr * 0.5:  # too tight, skip
                    continue

                return self._build_signal(
                    mtf=mtf,
                    direction="LONG",
                    entry=entry,
                    stop=stop,
                    instrument=instrument,
                    reason="5m bullish FVG nested in H1 bullish FVG, HTF bias confirms",
                    confidence_base=75,
                )
        return None


class BearishFVGNested(BaseSetup):
    """Mirror of the bullish version."""
    name = "Bearish FVG Nested in H1 FVG"
    description = "5m bearish FVG inside an H1 bearish FVG with HTF bias confirming."
    direction = "SHORT"
    timeframe = "5m"
    htf_required = "1h"

    metadata = {
        "thesis": (
            "H1 bearish FVG marks institutional supply. When 5m price rallies "
            "into that zone and prints its own bearish FVG, sellers are defending "
            "the higher-TF imbalance. Short the 5m FVG, stop above the H1 FVG top."
        ),
        "time_windows": ["rth_open_peak", "morning_session", "afternoon_session"],
        "preferred_instruments": ["NQ", "ES", "YM"],
        "correlation_requirement": "majority_aligned",
        "context_required": [],
        "context_avoid": ["fomc_week"],
        "skip_if_earnings_for": [],
        "min_relative_volume": 0.8,
        "skip_in_news_blackout": True,
        "author": "system",
        "added_date": "2026-04-20",
        "tags": ["fvg", "mtf", "trend-following"],
    }

    def detect(self, mtf, correlation, context, instrument):
        ltf = mtf.engine_for("5m")
        htf = mtf.engine_for("1h")
        if not ltf or not htf:
            return None

        if mtf.structure("1h") != "bearish":
            return None

        if correlation and not correlation.majority_aligned("SHORT"):
            return None

        last_price = ltf.candles[-1].close
        atr = ltf.atr()[-1]

        for h1_fvg in htf.fvgs:
            if h1_fvg.kind != "bearish" or h1_fvg.mitigation == "full":
                continue
            if not (h1_fvg.bottom - atr <= last_price <= h1_fvg.top + atr):
                continue

            for fvg in ltf.fvgs[-20:]:
                if fvg.kind != "bearish" or fvg.mitigation == "full":
                    continue
                if not (h1_fvg.bottom <= fvg.top <= h1_fvg.top):
                    continue

                entry = fvg.top
                stop = h1_fvg.top + atr
                if stop - entry < atr * 0.5:
                    continue

                return self._build_signal(
                    mtf=mtf,
                    direction="SHORT",
                    entry=entry,
                    stop=stop,
                    instrument=instrument,
                    reason="5m bearish FVG nested in H1 bearish FVG, HTF bias confirms",
                    confidence_base=75,
                )
        return None
