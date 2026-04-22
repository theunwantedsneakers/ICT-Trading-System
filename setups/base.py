"""
setups/base.py
==============
Every setup is a Python class that inherits from BaseSetup.

The base class enforces a common contract:
  - Class-level metadata (name, timeframe, direction, etc.)
  - is_eligible(...)   → cheap pre-filter (right window? right context?)
  - detect(...)        → the actual ICT logic. Returns TradingSignal or None.

The SetupRunner auto-discovers all subclasses in this folder and runs them.
"""

from __future__ import annotations
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Dict, List, Optional, TYPE_CHECKING

# avoid circular imports — setups can refer to these types but they only
# get resolved at runtime
if TYPE_CHECKING:
    from mtf_engine import MultiTimeframeAnalysis
    from correlation import CorrelationReport
    from context import DailyContext
    from ict_engine import TradingSignal


class BaseSetup(ABC):
    """All ICT setups inherit from this."""

    # ---- class metadata (override) ----
    name: str = "Unnamed Setup"
    description: str = "Describe what this setup looks for in one sentence."
    direction: str = "BOTH"   # 'LONG' | 'SHORT' | 'BOTH'
    timeframe: str = "5m"     # the LTF where we look for entries
    htf_required: str = "1h"  # the HTF that must agree

    # ---- metadata dict (override or set in __init__) ----
    # Everything below is the "trade idea" template the user fills in.
    metadata: Dict = {
        # WHY this trade works in plain English. The AI sees this.
        "thesis": "",

        # When during the day this setup typically forms.
        # Use volume window names from ict_config_v2.json:
        #   rth_open_peak, morning_session, afternoon_session, closing_hour_peak
        "time_windows": [],

        # Which instruments this setup applies to.
        "preferred_instruments": ["NQ", "ES", "YM"],

        # Cross-instrument requirements:
        #   "all_aligned"      → NQ/ES/YM must all agree
        #   "majority_aligned" → at least 2 of 3 agree
        #   "any"              → no requirement
        "correlation_requirement": "any",

        # Real-world context tags:
        "context_required": [],   # e.g. ["risk_on"] – setup ONLY runs if tag present
        "context_avoid": [],      # e.g. ["fomc_week"] – setup SKIPS if tag present
        "skip_if_earnings_for": [],  # e.g. ["NVDA"] – skip if NVDA reports today

        # Hard-fail filters:
        "min_relative_volume": 0.8,
        "skip_in_news_blackout": True,

        # Bookkeeping:
        "author": "anonymous",
        "added_date": "",
        "tags": [],   # free-form labels for grouping
    }

    # =================================================================
    # ELIGIBILITY (fast pre-filter)
    # =================================================================
    def is_eligible(self,
                    context: Optional["DailyContext"],
                    current_window: str,
                    instrument: str,
                    in_news_blackout: bool) -> bool:
        """Should we even bother running detect() right now?"""

        # 1. Instrument check
        prefs = self.metadata.get("preferred_instruments", [])
        if prefs and instrument not in prefs:
            return False

        # 2. Time window check
        windows = self.metadata.get("time_windows", [])
        if windows and current_window not in windows:
            return False

        # 3. News blackout
        if self.metadata.get("skip_in_news_blackout", True) and in_news_blackout:
            return False

        # 4. Context tags
        if context is not None:
            avoid = self.metadata.get("context_avoid", [])
            if avoid and context.has_any_tag(avoid):
                return False

            required = self.metadata.get("context_required", [])
            if required and not context.has_any_tag(required):
                return False

            skip_earnings = self.metadata.get("skip_if_earnings_for", [])
            if any(context.has_earnings(t) for t in skip_earnings):
                return False

        return True

    # =================================================================
    # DETECTION (the actual ICT logic)
    # =================================================================
    @abstractmethod
    def detect(self,
               mtf: "MultiTimeframeAnalysis",
               correlation: Optional["CorrelationReport"],
               context: Optional["DailyContext"],
               instrument: str) -> Optional["TradingSignal"]:
        """
        Look at the multi-TF data and return a TradingSignal if the setup
        is currently present, else None.

        You have access to:
          - mtf.engine_for("5m"), mtf.engine_for("1h"), etc.
            → each is an ICTEngine with detected order_blocks, fvgs, structure
          - mtf.alignment_score(self.timeframe, "LONG"/"SHORT")
            → how many higher TFs confirm the direction
          - correlation.all_aligned("LONG") / .divergence(instrument)
          - context.has_tag(...), context.has_earnings(...)
        """
        ...

    # =================================================================
    # HELPERS (commonly needed in detect())
    # =================================================================
    def _build_signal(self,
                      mtf: "MultiTimeframeAnalysis",
                      direction: str,
                      entry: float,
                      stop: float,
                      instrument: str,
                      reason: str = "",
                      confidence_base: float = 70.0) -> "TradingSignal":
        """Build a TradingSignal with multi-TF context already filled in."""
        from ict_engine import TradingSignal

        ltf_engine = mtf.engine_for(self.timeframe)
        last = ltf_engine.candles[-1]

        # Confidence: base + alignment bonus, capped at 100
        align = mtf.alignment_score(self.timeframe, direction)
        confidence = confidence_base + align["agreed"] * 5
        confidence = min(confidence, 100.0)

        r = abs(entry - stop)
        sign = 1 if direction == "LONG" else -1

        return TradingSignal(
            signal_id=f"{self.name.replace(' ', '_').upper()}_"
                      f"{last.timestamp.strftime('%Y%m%d_%H%M')}",
            timestamp=last.timestamp,
            instrument=instrument,
            direction=direction,
            setup_type=self.name,
            confidence=round(confidence, 1),
            entry=round(entry, 2),
            stop=round(stop, 2),
            targets=[
                {"level": round(entry + sign * r * 1, 2), "ratio": "1:1", "exit_pct": 25},
                {"level": round(entry + sign * r * 2, 2), "ratio": "2:1", "exit_pct": 25},
                {"level": round(entry + sign * r * 3, 2), "ratio": "3:1", "exit_pct": 25},
                {"level": round(entry + sign * r * 5, 2), "ratio": "5:1", "exit_pct": 25},
            ],
            risk_points=round(r, 2),
            session_window="",       # filled by SetupRunner
            in_news_blackout=False,  # filtered by is_eligible
            near_news_event=None,
            relative_volume=1.0,
            notes=[
                f"reason={reason}" if reason else "",
                f"htf_aligned={align['agreed']}/{align['total']}",
                f"htf_breakdown={align['breakdown']}",
            ],
        )
