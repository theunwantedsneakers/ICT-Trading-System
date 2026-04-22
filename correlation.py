"""
correlation.py
==============
NQ, ES, YM normally move together. When they don't, that's information.

CorrelationReport answers questions like:
  - Are all three confirming a direction?  (high-conviction setup)
  - Is one leading and others lagging?     (rotation play)
  - Are they diverging?                    (caution / contrarian)
"""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import Dict, List, Optional
from mtf_engine import MTFData


@dataclass
class CorrelationReport:
    """
    Cross-instrument snapshot built from MTFData for each instrument.
    Recent change is computed over the last `lookback` 5-min bars (default 12 = 1h).
    """
    by_instrument: Dict[str, MTFData]
    lookback_bars: int = 12  # 1 hour of 5-min bars

    last_close: Dict[str, float] = field(default_factory=dict)
    pct_change: Dict[str, float] = field(default_factory=dict)
    direction: Dict[str, str] = field(default_factory=dict)

    def __post_init__(self):
        for inst, mtf in self.by_instrument.items():
            candles = mtf.get("5m") or (mtf.get(mtf.available()[0])
                                         if mtf.available() else [])
            if len(candles) < self.lookback_bars + 1:
                continue
            recent = candles[-1].close
            past = candles[-self.lookback_bars - 1].close
            self.last_close[inst] = recent
            self.pct_change[inst] = (recent - past) / past * 100
            self.direction[inst] = "up" if recent > past else "down"

    # ---- queries ----
    def all_aligned(self, direction: str) -> bool:
        """All instruments confirm the same direction."""
        target = "up" if direction == "LONG" else "down"
        return (len(self.direction) > 0 and
                all(d == target for d in self.direction.values()))

    def majority_aligned(self, direction: str) -> bool:
        """At least 2 of 3 confirm."""
        target = "up" if direction == "LONG" else "down"
        agree = sum(1 for d in self.direction.values() if d == target)
        return agree >= max(2, len(self.direction) - 1)

    def leader(self) -> Optional[str]:
        """Which instrument is moving the most (signed)?"""
        if not self.pct_change:
            return None
        return max(self.pct_change, key=lambda k: abs(self.pct_change[k]))

    def divergence(self, primary: str) -> Optional[str]:
        """
        Returns:
          'leading_up'   if primary is up and others are flat/down
          'leading_down' if primary is down and others are flat/up
          'lagging_up'   if others are up but primary is flat/down
          'lagging_down' if others are down but primary is flat/up
          None           if they're broadly aligned
        """
        if primary not in self.pct_change:
            return None
        primary_pc = self.pct_change[primary]
        others = {k: v for k, v in self.pct_change.items() if k != primary}
        if not others:
            return None
        avg_others = sum(others.values()) / len(others)

        # divergence threshold: 0.1% absolute gap
        gap = primary_pc - avg_others
        if abs(gap) < 0.1:
            return None
        if primary_pc > 0 and avg_others <= 0:
            return "leading_up"
        if primary_pc < 0 and avg_others >= 0:
            return "leading_down"
        if primary_pc <= 0 and avg_others > 0:
            return "lagging_up"
        if primary_pc >= 0 and avg_others < 0:
            return "lagging_down"
        return None

    def to_dict(self) -> Dict:
        return {
            "lookback_bars": self.lookback_bars,
            "last_close": self.last_close,
            "pct_change": {k: round(v, 3) for k, v in self.pct_change.items()},
            "direction": self.direction,
            "leader": self.leader(),
        }
