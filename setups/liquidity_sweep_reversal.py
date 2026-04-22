"""
setups/liquidity_sweep_reversal.py
==================================
Classic ICT stop-hunt entry, multi-TF version.

Pattern: price wicks below recent 5m swing low (sweeping sell-side liquidity),
immediately reclaims, and 1h structure is bullish. We enter long on the reclaim.

This is the high-probability ICT scenario: institutions force a stop-run to fill
buy orders, then drive price back into the H1 trend.
"""

from __future__ import annotations
from typing import Optional, TYPE_CHECKING
from setups.base import BaseSetup

if TYPE_CHECKING:
    from mtf_engine import MultiTimeframeAnalysis
    from correlation import CorrelationReport
    from context import DailyContext
    from ict_engine import TradingSignal


class BullishLiquiditySweep(BaseSetup):
    name = "Bullish Liquidity Sweep & Reclaim"
    description = ("Sweep of recent 5m swing low, immediate reclaim, "
                   "with bullish H1 bias and majority NQ/ES/YM agreement.")
    direction = "LONG"
    timeframe = "5m"
    htf_required = "1h"

    metadata = {
        "thesis": (
            "Stop hunt at recent swing low fills institutional buy orders. "
            "When the next 5m candle reclaims the swept low and 1h structure "
            "is intact bullish, we have asymmetric R/R: stop just under the "
            "wick low, target back to recent swing high or HTF FVG."
        ),
        "time_windows": ["rth_open_peak", "morning_session", "closing_hour_peak"],
        "preferred_instruments": ["NQ", "ES", "YM"],
        "correlation_requirement": "any",  # this works even on divergence
        "context_required": [],
        "context_avoid": ["fomc_week"],
        "skip_if_earnings_for": [],
        "min_relative_volume": 1.0,  # need real volume on the sweep
        "skip_in_news_blackout": True,
        "author": "system",
        "added_date": "2026-04-20",
        "tags": ["liquidity-sweep", "reversal", "stop-hunt"],
    }

    def detect(self, mtf, correlation, context, instrument):
        ltf = mtf.engine_for("5m")
        if not ltf or len(ltf.candles) < 30:
            return None

        # 1. HTF must be bullish (we're trading with the H1 trend)
        if mtf.structure("1h") != "bullish":
            return None

        # 2. Find recent swing low (lookback 10 bars before the last 3)
        candles = ltf.candles
        swing_window = candles[-13:-3]
        if not swing_window:
            return None
        swing_low = min(c.low for c in swing_window)
        swing_low_idx = next(i for i, c in enumerate(swing_window)
                             if c.low == swing_low)

        # 3. Look at the last 3 candles for sweep + reclaim pattern
        last3 = candles[-3:]
        atr = ltf.atr()[-1]

        # Sweep bar: any of the last 3 bars wicked below swing_low
        sweep_bar = None
        for c in last3:
            if c.low < swing_low and c.close > swing_low:
                # wicked below but closed above — reclaim
                sweep_bar = c
                break

        if not sweep_bar:
            return None

        # 4. Confirm last bar is bullish or at least not making a new low
        last = candles[-1]
        if last.low <= sweep_bar.low:
            return None  # still being swept — not a reclaim yet

        # 5. Build signal: entry above the sweep bar's high, stop below its low
        entry = sweep_bar.high
        stop = sweep_bar.low - atr * 0.25

        if entry - stop < atr * 0.5:
            return None  # too tight

        return self._build_signal(
            mtf=mtf,
            direction="LONG",
            entry=entry,
            stop=stop,
            instrument=instrument,
            reason=(f"swept swing low @ {swing_low:.2f}, reclaimed on bar "
                    f"@ {sweep_bar.timestamp.strftime('%H:%M')}, H1 bullish"),
            confidence_base=78,
        )


class BearishLiquiditySweep(BaseSetup):
    """Mirror: sweep of recent 5m swing high, immediate rejection, H1 bearish."""
    name = "Bearish Liquidity Sweep & Reclaim"
    description = ("Sweep of recent 5m swing high, immediate rejection, "
                   "with bearish H1 bias.")
    direction = "SHORT"
    timeframe = "5m"
    htf_required = "1h"

    metadata = {
        "thesis": (
            "Stop hunt at recent swing high fills institutional sell orders. "
            "When the next 5m candle rejects the swept high and 1h structure "
            "is intact bearish, we get a high-conviction short."
        ),
        "time_windows": ["rth_open_peak", "morning_session", "closing_hour_peak"],
        "preferred_instruments": ["NQ", "ES", "YM"],
        "correlation_requirement": "any",
        "context_required": [],
        "context_avoid": ["fomc_week"],
        "skip_if_earnings_for": [],
        "min_relative_volume": 1.0,
        "skip_in_news_blackout": True,
        "author": "system",
        "added_date": "2026-04-20",
        "tags": ["liquidity-sweep", "reversal", "stop-hunt"],
    }

    def detect(self, mtf, correlation, context, instrument):
        ltf = mtf.engine_for("5m")
        if not ltf or len(ltf.candles) < 30:
            return None

        if mtf.structure("1h") != "bearish":
            return None

        candles = ltf.candles
        swing_window = candles[-13:-3]
        if not swing_window:
            return None
        swing_high = max(c.high for c in swing_window)

        last3 = candles[-3:]
        atr = ltf.atr()[-1]

        sweep_bar = None
        for c in last3:
            if c.high > swing_high and c.close < swing_high:
                sweep_bar = c
                break

        if not sweep_bar:
            return None

        last = candles[-1]
        if last.high >= sweep_bar.high:
            return None

        entry = sweep_bar.low
        stop = sweep_bar.high + atr * 0.25

        if stop - entry < atr * 0.5:
            return None

        return self._build_signal(
            mtf=mtf,
            direction="SHORT",
            entry=entry,
            stop=stop,
            instrument=instrument,
            reason=(f"swept swing high @ {swing_high:.2f}, rejected on bar "
                    f"@ {sweep_bar.timestamp.strftime('%H:%M')}, H1 bearish"),
            confidence_base=78,
        )
