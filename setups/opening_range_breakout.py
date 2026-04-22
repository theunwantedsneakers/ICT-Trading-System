"""
setups/opening_range_breakout.py
=================================
HOW THIS WAS BUILT:
    cp setups/_template.py setups/opening_range_breakout.py
    # Then filled in the metadata and detect() below.

TRADE IDEA:
    Every RTH session, the first 30 minutes (9:30–10:00 ET) set an
    "Opening Range" — the high and low of those six 5-minute bars.

    Institutional positioning usually plays out either:
        (a) A trend day: breaks out of the OR within the first 2 hours and
            never looks back.
        (b) A rotation day: fakes one direction, reverses, trends the other.

    We only trade (a) — confirmed trend days — where:
        1. The H1 trend bias matches the breakout direction.
        2. NQ/ES/YM are majority-aligned.
        3. The break candle closes outside the OR with real volume.
        4. We're past 10:00 (OR is fully formed) but before 12:00 (still
           early enough to get 2–3R before lunch chop).

ENTRY / EXIT:
    LONG:  entry = OR high,  stop = OR low  - 0.25 ATR
    SHORT: entry = OR low,   stop = OR high + 0.25 ATR
    Targets: 1:1 / 2:1 / 3:1 / 5:1 from entry, exiting 25% at each.

CONTEXT FILTERS:
    - Skip on FOMC days (afternoon reversal risk)
    - Skip if major tech earnings today (NQ-specific sentiment risk)
    - Skip if tagged "low_liquidity" or "holiday_thinned"

BACKTEST NOTE:
    Run:  python main.py backtest NQ=F 5m NQ 60d
    Focus on `breakdown_by_window.morning_session` in the report.
    This setup fires only in morning_session (10:00–12:00) after the
    opening range is established.
"""

from __future__ import annotations
from typing import Optional, List, TYPE_CHECKING
from datetime import time
from zoneinfo import ZoneInfo

from setups.base import BaseSetup

if TYPE_CHECKING:
    from mtf_engine import MultiTimeframeAnalysis
    from correlation import CorrelationReport
    from context import DailyContext
    from ict_engine import TradingSignal, Candle


_ET = ZoneInfo("America/New_York")
_OR_START = time(9, 30)   # RTH open
_OR_END   = time(10, 0)   # OR complete after 6 bars × 5 min


class OpeningRangeBreakout(BaseSetup):
    """
    Trade a confirmed RTH Opening Range breakout when H1 trend and
    NQ/ES/YM correlation both confirm the direction.
    """

    name        = "Opening Range Breakout"
    description = ("Break of 9:30–10:00 ET range with H1 confirmation "
                   "and majority NQ/ES/YM alignment.")
    direction   = "BOTH"
    timeframe   = "5m"
    htf_required = "1h"

    metadata = {
        # ── WHY this trade works ────────────────────────────────────────
        "thesis": (
            "The first 30 minutes of RTH establish the day's Opening Range. "
            "On trend days, price breaks out of this range and doesn't return. "
            "Entering on the break with H1 confirmation and multi-index "
            "agreement filters to genuine trend days, avoiding false breaks."
        ),

        # ── WHEN to look ────────────────────────────────────────────────
        # morning_session = 10:30–12:00, but we also catch 10:00–10:30
        # during rth_open_peak. Allow both so we don't miss early breaks.
        "time_windows": ["rth_open_peak", "morning_session"],

        # ── WHICH instruments ───────────────────────────────────────────
        "preferred_instruments": ["NQ", "ES", "YM"],

        # ── CORRELATION ─────────────────────────────────────────────────
        "correlation_requirement": "majority_aligned",

        # ── REAL-WORLD CONTEXT filters ──────────────────────────────────
        "context_required": [],
        "context_avoid": [
            "fomc_week",        # FOMC reversal risk
            "low_liquidity",    # holiday/summer spreads
            "holiday_thinned",
        ],
        "skip_if_earnings_for": [
            "NVDA", "MSFT", "AAPL", "GOOGL", "AMZN", "META",
        ],  # Big-tech earnings day = NQ sentiment too noisy

        # ── HARD FILTERS ────────────────────────────────────────────────
        "min_relative_volume": 0.9,      # breakout needs real participation
        "skip_in_news_blackout": True,

        # ── BOOKKEEPING ─────────────────────────────────────────────────
        "author":     "template_demo",
        "added_date": "2026-04-20",
        "tags": ["opening-range", "trend-day", "breakout"],
    }

    # ─────────────────────────────────────────────────────────────────────
    # HELPERS
    # ─────────────────────────────────────────────────────────────────────

    @staticmethod
    def _opening_range(candles: List["Candle"]):
        """
        Extract today's Opening Range (9:30–10:00 ET) from the 5m bar list.
        Returns (or_high, or_low, or_bars) or (None, None, []) if not formed.
        """
        if not candles:
            return None, None, []
        today = candles[-1].timestamp.astimezone(_ET).date()
        or_bars = [
            c for c in candles
            if c.timestamp.astimezone(_ET).date() == today
            and _OR_START <= c.timestamp.astimezone(_ET).time() < _OR_END
        ]
        if len(or_bars) < 5:   # need at least 5 of 6 OR bars
            return None, None, []
        return (
            max(b.high for b in or_bars),
            min(b.low  for b in or_bars),
            or_bars,
        )

    # ─────────────────────────────────────────────────────────────────────
    # DETECTION
    # ─────────────────────────────────────────────────────────────────────

    def detect(
        self,
        mtf:         "MultiTimeframeAnalysis",
        correlation: Optional["CorrelationReport"],
        context:     Optional["DailyContext"],
        instrument:  str,
    ) -> Optional["TradingSignal"]:

        ltf = mtf.engine_for("5m")
        if not ltf or len(ltf.candles) < 20:
            return None

        last       = ltf.candles[-1]
        last_et    = last.timestamp.astimezone(_ET)
        last_price = last.close
        atr        = ltf.atr()[-1]

        # ── 1. OR must be fully formed (past 10:00 ET) ──────────────────
        if last_et.time() < _OR_END:
            return None

        or_high, or_low, or_bars = self._opening_range(ltf.candles)
        if or_high is None:
            return None

        or_range = or_high - or_low
        if or_range < atr * 0.4:    # OR too tight → skip (choppy open)
            return None

        # ── 2. Correlation check ─────────────────────────────────────────
        if correlation:
            is_long_day  = (last_price > or_high and
                            correlation.majority_aligned("LONG"))
            is_short_day = (last_price < or_low  and
                            correlation.majority_aligned("SHORT"))
        else:
            is_long_day  = last_price > or_high
            is_short_day = last_price < or_low

        if not is_long_day and not is_short_day:
            return None

        # ── 3. HTF bias must agree ───────────────────────────────────────
        h1_struct = mtf.structure("1h")
        if is_long_day  and h1_struct != "bullish":
            return None
        if is_short_day and h1_struct != "bearish":
            return None

        # ── 4. The breakout candle closed outside the range ──────────────
        #    (prevents chasing an intra-bar wick)
        if is_long_day  and last.close <= or_high:
            return None
        if is_short_day and last.close >= or_low:
            return None

        # ── 5. Not too far extended past the range ───────────────────────
        if is_long_day  and last.close > or_high + atr * 2.5:
            return None    # too late, missed the move
        if is_short_day and last.close < or_low  - atr * 2.5:
            return None

        # ── 6. Build the signal ──────────────────────────────────────────
        if is_long_day:
            entry  = or_high
            stop   = or_low - atr * 0.25
            reason = (f"OR break LONG: OR={or_low:.2f}–{or_high:.2f} "
                      f"(range {or_range:.1f}pts), H1={h1_struct}")
            direction = "LONG"
        else:
            entry  = or_low
            stop   = or_high + atr * 0.25
            reason = (f"OR break SHORT: OR={or_low:.2f}–{or_high:.2f} "
                      f"(range {or_range:.1f}pts), H1={h1_struct}")
            direction = "SHORT"

        if abs(entry - stop) < atr * 0.5:
            return None     # risk too small relative to ATR → skip

        return self._build_signal(
            mtf=mtf,
            direction=direction,
            entry=entry,
            stop=stop,
            instrument=instrument,
            reason=reason,
            confidence_base=72,
        )
