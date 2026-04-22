"""
context.py
==========
Loads daily real-world context that the engine alone can't see:
  - Big earnings releases (NVDA tonight → cautious on NQ)
  - Geopolitical events (war escalation → risk-off)
  - Sector themes (tech leading, defensive rotation, etc.)
  - Macro narrative tags

The trader updates `daily_context.json` each morning. Setups can opt in or
out based on tags. The AI validator also reads this file when scoring trades.
"""

from __future__ import annotations
import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Dict, List, Set


@dataclass
class DailyContext:
    """Wraps the daily_context.json file with helpful queries."""
    path: str
    raw: Dict = field(default_factory=dict)

    @classmethod
    def load(cls, path: str = "daily_context.json") -> "DailyContext":
        p = Path(path)
        if not p.exists():
            # Return empty context — never crash on missing file
            return cls(path=path, raw={"date": str(date.today()),
                                       "tags": [], "earnings_today": [],
                                       "events": [], "notes": ""})
        with open(p) as f:
            return cls(path=path, raw=json.load(f))

    @property
    def tags(self) -> Set[str]:
        return set(self.raw.get("tags", []))

    @property
    def earnings_today(self) -> List[str]:
        return self.raw.get("earnings_today", [])

    @property
    def earnings_after_close(self) -> List[str]:
        return self.raw.get("earnings_after_close", [])

    @property
    def notes(self) -> str:
        return self.raw.get("notes", "")

    @property
    def macro_bias(self) -> str:
        """One of: 'risk_on', 'risk_off', 'neutral'"""
        return self.raw.get("macro_bias", "neutral")

    def has_tag(self, tag: str) -> bool:
        return tag in self.tags

    def has_any_tag(self, tags: List[str]) -> bool:
        return any(t in self.tags for t in tags)

    def has_earnings(self, ticker: str) -> bool:
        t = ticker.upper()
        return (t in [x.upper() for x in self.earnings_today]
                or t in [x.upper() for x in self.earnings_after_close])

    def summary(self) -> str:
        """One-line summary for log/AI context."""
        parts = [f"date={self.raw.get('date')}", f"bias={self.macro_bias}"]
        if self.tags:
            parts.append(f"tags={sorted(self.tags)}")
        if self.earnings_today:
            parts.append(f"earnings_today={self.earnings_today}")
        if self.earnings_after_close:
            parts.append(f"earnings_AMC={self.earnings_after_close}")
        if self.notes:
            parts.append(f"notes={self.notes[:60]}...")
        return " | ".join(parts)


# =====================================================================
# Schema reference (also written into daily_context.json by daily_update.py)
# =====================================================================

SAMPLE_CONTEXT = {
    "date": "2026-04-20",
    "macro_bias": "neutral",
    "tags": [
        "earnings_week",
        "fomc_week"
    ],
    "earnings_today": [
        "NFLX"
    ],
    "earnings_after_close": [
        "TSLA"
    ],
    "events": [
        {"time": "08:30", "name": "Existing Home Sales", "tier": 3},
        {"time": "10:00", "name": "Leading Indicators", "tier": 3}
    ],
    "geopolitical": [
        "US-China trade talks resuming",
        "Middle East tensions elevated"
    ],
    "sector_themes": {
        "tech": "leading",
        "energy": "weak",
        "financials": "neutral"
    },
    "notes": "Earnings-heavy week. NFP Friday. Watch NVDA AMC for NQ direction tomorrow.",
    "available_tags_reference": [
        "earnings_week", "fomc_week", "cpi_week", "nfp_week",
        "war_escalation", "trade_war", "geopolitical_calm",
        "risk_on", "risk_off", "low_liquidity",
        "tech_leading", "value_rotation", "small_cap_strength",
        "holiday_thinned", "summer_doldrums", "expiry_friday"
    ]
}


def write_sample_context(path: str = "daily_context.json") -> None:
    """Helper to scaffold an editable context file."""
    with open(path, "w") as f:
        json.dump(SAMPLE_CONTEXT, f, indent=2)
