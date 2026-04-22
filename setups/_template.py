"""
setups/_template.py
===================
COPY THIS FILE to create a new setup.

  cp setups/_template.py setups/my_idea.py

Files starting with `_` are ignored by the auto-discoverer, so this template
won't run. Once you copy it and rename, it will be loaded automatically.

The template walks you through every field you need to fill in. Every block
is commented with WHY the field matters and what to put there.
"""

from __future__ import annotations
from typing import Optional, TYPE_CHECKING

from setups.base import BaseSetup

if TYPE_CHECKING:
    from mtf_engine import MultiTimeframeAnalysis
    from correlation import CorrelationReport
    from context import DailyContext
    from ict_engine import TradingSignal


class MyNewSetup(BaseSetup):
    """
    ONE-LINE DESCRIPTION of what this setup looks for.

    Example: "Bullish FVG on 5m that aligns with H1 bullish OB retest."
    """

    # =================================================================
    # IDENTITY
    # =================================================================
    name = "My New Setup"             # Shows up in logs and AI prompts
    description = "Replace this with your one-line description."
    direction = "LONG"                # 'LONG' | 'SHORT' | 'BOTH'
    timeframe = "5m"                  # Where you look for the entry
    htf_required = "1h"               # Which HTF must align

    # =================================================================
    # METADATA — the "trade idea template" the user asked for
    # =================================================================
    metadata = {
        # ----- WHY does this trade work? Plain English. -----
        # The AI validator sees this and uses it when deciding TAKE/WAIT/SKIP.
        # A good thesis names the imbalance, the catalyst, and the failure.
        "thesis": (
            "When the H1 chart prints a bullish FVG and price retraces to it "
            "during the RTH morning, institutions defend the level. We enter "
            "long on the 5m FVG retest within the H1 zone."
        ),

        # ----- WHEN during the day does this typically form? -----
        # Use window names from ict_config_v2.json:
        #   rth_open_peak     09:30-10:30
        #   morning_session   10:30-12:00
        #   afternoon_session 13:30-15:00
        #   closing_hour_peak 15:00-16:00
        # Empty list = run any time during a tradable window.
        "time_windows": ["rth_open_peak", "morning_session"],

        # ----- WHICH instruments does this work for? -----
        "preferred_instruments": ["NQ", "ES"],

        # ----- CORRELATION requirements between NQ/ES/YM -----
        # "all_aligned"      → all three must move same direction
        # "majority_aligned" → at least 2 of 3 must agree
        # "any"              → no requirement
        "correlation_requirement": "majority_aligned",

        # ----- REAL-WORLD CONTEXT requirements -----
        # context_required: setup ONLY runs if the user tagged the day with
        #                   one of these in daily_context.json
        # context_avoid:    setup is SKIPPED if the user tagged the day with
        #                   one of these
        # skip_if_earnings_for: list of tickers — skip if they report today
        "context_required": [],
        "context_avoid": ["fomc_week", "war_escalation"],
        "skip_if_earnings_for": [],   # e.g. ["NVDA"] for NQ-sensitive setups

        # ----- HARD FILTERS -----
        "min_relative_volume": 0.8,
        "skip_in_news_blackout": True,

        # ----- BOOKKEEPING -----
        "author": "your_name",
        "added_date": "YYYY-MM-DD",
        "tags": ["fvg", "mtf-aligned"],
    }

    # =================================================================
    # DETECTION LOGIC — your edge lives here
    # =================================================================
    def detect(self,
               mtf: "MultiTimeframeAnalysis",
               correlation: Optional["CorrelationReport"],
               context: Optional["DailyContext"],
               instrument: str) -> Optional["TradingSignal"]:
        """
        Look at the multi-timeframe state and return a TradingSignal if
        the setup is currently present, else None.

        AVAILABLE TOOLS:
          mtf.engine_for("5m")     → ICTEngine with detected OBs, FVGs
          mtf.engine_for("1h")     → same, for 1h timeframe
          mtf.structure("1h")      → "bullish" | "bearish" | "neutral"
          mtf.alignment_score(self.timeframe, "LONG")
              → {"agreed": N, "total": M, "pct": float, "breakdown": ...}
          correlation.all_aligned("LONG")
          correlation.majority_aligned("LONG")
          correlation.divergence(instrument)
              → "leading_up" | "lagging_down" | None
          context.has_tag("risk_on")
          context.has_earnings("NVDA")

          self._build_signal(mtf, direction, entry, stop, instrument,
                             reason="...", confidence_base=70)
              → returns a fully-formed TradingSignal with HTF alignment baked in
        """

        # --- STEP 1: get the engines for each TF you care about
        ltf = mtf.engine_for(self.timeframe)        # e.g. 5m
        htf = mtf.engine_for(self.htf_required)     # e.g. 1h
        if not ltf or not htf:
            return None

        # --- STEP 2: check HTF bias
        if mtf.structure(self.htf_required) != "bullish":
            return None

        # --- STEP 3: optional correlation check
        if correlation and self.metadata["correlation_requirement"] == "majority_aligned":
            if not correlation.majority_aligned("LONG"):
                return None

        # --- STEP 4: look for the actual setup geometry
        # Find a bullish HTF FVG that price is near
        last_price = ltf.candles[-1].close
        atr = ltf.atr()[-1]

        for htf_fvg in htf.fvgs:
            if htf_fvg.kind != "bullish" or htf_fvg.mitigation == "full":
                continue
            # is price inside or just below the H1 FVG?
            if not (htf_fvg.bottom - atr * 2 <= last_price <= htf_fvg.top + atr):
                continue

            # Find a 5m FVG inside the H1 FVG zone
            for ltf_fvg in ltf.fvgs:
                if ltf_fvg.kind != "bullish" or ltf_fvg.mitigation == "full":
                    continue
                if not (htf_fvg.bottom <= ltf_fvg.bottom <= htf_fvg.top):
                    continue

                # Found it — build the signal
                entry = ltf_fvg.bottom
                stop = htf_fvg.bottom - atr
                return self._build_signal(
                    mtf=mtf,
                    direction="LONG",
                    entry=entry,
                    stop=stop,
                    instrument=instrument,
                    reason=("5m FVG nested inside H1 FVG, both bullish, "
                            "HTF bias confirms"),
                    confidence_base=75,  # +5 per HTF that confirms via _build_signal
                )

        return None
