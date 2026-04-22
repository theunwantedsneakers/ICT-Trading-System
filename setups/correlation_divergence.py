"""
setups/correlation_divergence.py
================================
Cross-instrument divergence setups across NQ, ES, and YM.

Ten patterns enumerated, organized by priority. NQ / MNQ trades come first;
ES and YM only fire when NQ is genuinely not part of the move.

  ┌─────────────────────────────────────────────────────────────┐
  │ Tier   Pattern                              Trade           │
  ├─────────────────────────────────────────────────────────────┤
  │  1     Rotation Into Tech                   LONG  NQ/MNQ    │
  │  1     Rotation Out Of Tech                 SHORT NQ/MNQ    │
  │  2     NQ Leading Up                        LONG  NQ/MNQ    │
  │  2     NQ Leading Down                      SHORT NQ/MNQ    │
  │  3     NQ Lagging Up (catch-up)             LONG  NQ/MNQ    │
  │  3     NQ Lagging Down (catch-down)         SHORT NQ/MNQ    │
  │  4     ES Leading Up (NQ truly out)         LONG  ES/MES    │
  │  4     ES Leading Down (NQ truly out)       SHORT ES/MES    │
  │  5     YM Value Rally Only                  LONG  YM/MYM    │
  │  5     YM Value Decline Only                SHORT YM/MYM    │
  └─────────────────────────────────────────────────────────────┘

Tiering also reflects confidence_base: rotation (80) > leading (78) >
catch-up (72) > ES fallback (70) > YM fallback (65). HTF alignment adds
+5 per confirming TF on top of that.

Mutual exclusivity: thresholds are chosen so only one pattern can be true
at a time given the same correlation snapshot. You won't get duplicate
signals.

Thresholds (all measured over the last 1h via CorrelationReport):
  CLEAR_MOVE_PCT = 0.10   → "clearly moving"
  NEUTRAL_PCT    = 0.05   → "essentially flat"
"""

from __future__ import annotations
from typing import Optional, Tuple, TYPE_CHECKING
from setups.base import BaseSetup

if TYPE_CHECKING:
    from mtf_engine import MultiTimeframeAnalysis
    from correlation import CorrelationReport
    from context import DailyContext
    from ict_engine import TradingSignal


# =====================================================================
# Thresholds
# =====================================================================
CLEAR_MOVE_PCT = 0.10   # at least this % move = "clearly moving"
NEUTRAL_PCT = 0.05      # absolute % below this = "essentially flat"


def _is_up(pct: float) -> bool:
    return pct > CLEAR_MOVE_PCT


def _is_down(pct: float) -> bool:
    return pct < -CLEAR_MOVE_PCT


def _is_flat(pct: float) -> bool:
    return abs(pct) <= NEUTRAL_PCT


def _is_neutral_or_down(pct: float) -> bool:
    """Flat or mildly down — but not clearly down (rotation case)."""
    return pct <= NEUTRAL_PCT and pct > -CLEAR_MOVE_PCT


def _is_neutral_or_up(pct: float) -> bool:
    """Flat or mildly up — but not clearly up (rotation case)."""
    return pct >= -NEUTRAL_PCT and pct < CLEAR_MOVE_PCT


# =====================================================================
# Entry helpers
# =====================================================================
def _find_long_entry(ltf, max_dist_atr: float = 2.5
                     ) -> Tuple[Optional[float], Optional[float]]:
    """Best long entry: nearest unmitigated bullish FVG, fall back to OB."""
    if not ltf or len(ltf.candles) < 20:
        return None, None
    last = ltf.candles[-1].close
    atr = ltf.atr()[-1]
    if atr == 0:
        return None, None

    fvgs = [f for f in ltf.fvgs[-30:]
            if f.kind == "bullish" and f.mitigation != "full"
            and f.bottom < last and (last - f.top) < atr * max_dist_atr]
    if fvgs:
        best = max(fvgs, key=lambda f: f.bottom)  # closest below current price
        return best.bottom, best.bottom - atr

    obs = [ob for ob in ltf.order_blocks[-30:]
           if ob.kind == "bullish" and ob.level_high < last
           and (last - ob.level_high) < atr * max_dist_atr]
    if obs:
        best = max(obs, key=lambda o: o.level_high)
        return best.level_high, best.level_low - atr * 0.5

    return None, None


def _find_short_entry(ltf, max_dist_atr: float = 2.5
                      ) -> Tuple[Optional[float], Optional[float]]:
    """Best short entry: nearest unmitigated bearish FVG, fall back to OB."""
    if not ltf or len(ltf.candles) < 20:
        return None, None
    last = ltf.candles[-1].close
    atr = ltf.atr()[-1]
    if atr == 0:
        return None, None

    fvgs = [f for f in ltf.fvgs[-30:]
            if f.kind == "bearish" and f.mitigation != "full"
            and f.top > last and (f.bottom - last) < atr * max_dist_atr]
    if fvgs:
        best = min(fvgs, key=lambda f: f.top)  # closest above current price
        return best.top, best.top + atr

    obs = [ob for ob in ltf.order_blocks[-30:]
           if ob.kind == "bearish" and ob.level_low > last
           and (ob.level_low - last) < atr * max_dist_atr]
    if obs:
        best = min(obs, key=lambda o: o.level_low)
        return best.level_low, best.level_high + atr * 0.5

    return None, None


def _correlation_snapshot(correlation) -> Optional[Tuple[float, float, float]]:
    """Return (nq_pct, es_pct, ym_pct) or None if any missing."""
    if not correlation:
        return None
    nq = correlation.pct_change.get("NQ")
    es = correlation.pct_change.get("ES")
    ym = correlation.pct_change.get("YM")
    if nq is None or es is None or ym is None:
        return None
    return nq, es, ym


def _format_correlation(nq: float, es: float, ym: float) -> str:
    return f"NQ {nq:+.2f}% / ES {es:+.2f}% / YM {ym:+.2f}%"


# =====================================================================
# Common metadata template (overridden per setup)
# =====================================================================
def _base_metadata(thesis: str, tier: int, instruments: list,
                   tags: list, time_windows: list = None) -> dict:
    return {
        "thesis": thesis,
        "time_windows": time_windows or [
            "rth_open_peak", "morning_session", "closing_hour_peak"
        ],
        "preferred_instruments": instruments,
        "correlation_requirement": "any",  # we check correlation ourselves
        "context_required": [],
        "context_avoid": ["fomc_week", "war_escalation"],
        "skip_if_earnings_for": [],
        "min_relative_volume": 0.8,
        "skip_in_news_blackout": True,
        "author": "system",
        "added_date": "2026-04-20",
        "tags": ["correlation", "divergence"] + tags,
        "tier": tier,
    }


# =====================================================================
# TIER 1 — ROTATION (clearest cross-asset signal, highest priority)
# =====================================================================

class RotationIntoTech(BaseSetup):
    """
    NQ moving up while BOTH ES and YM are moving down.
    Explicit growth/value rotation — strongest divergence signal.
    """
    name = "Rotation Into Tech — Long NQ"
    description = "NQ up, both ES and YM down. Clear rotation into growth."
    direction = "LONG"
    timeframe = "5m"
    htf_required = "1h"
    metadata = _base_metadata(
        thesis=(
            "When NQ is up while ES and YM are both down, capital is rotating "
            "out of broad/value into tech specifically. This is the cleanest "
            "cross-asset signal — buyers are choosing NQ deliberately rather "
            "than riding a rising tide. Long NQ on the next 5m FVG retrace."
        ),
        tier=1,
        instruments=["NQ", "MNQ"],
        tags=["rotation", "tech-strength", "high-conviction"],
    )

    def detect(self, mtf, correlation, context, instrument):
        snap = _correlation_snapshot(correlation)
        if not snap:
            return None
        nq, es, ym = snap
        if not (_is_up(nq) and _is_down(es) and _is_down(ym)):
            return None
        if mtf.structure("1h") == "bearish":
            return None  # don't fight HTF on rotation
        ltf = mtf.engine_for("5m")
        entry, stop = _find_long_entry(ltf)
        if not entry:
            return None
        return self._build_signal(
            mtf=mtf, direction="LONG",
            entry=entry, stop=stop, instrument=instrument,
            reason=f"Rotation INTO tech: {_format_correlation(nq, es, ym)}",
            confidence_base=80,
        )


class RotationOutOfTech(BaseSetup):
    """NQ down while BOTH ES and YM up — explicit rotation out of growth."""
    name = "Rotation Out Of Tech — Short NQ"
    description = "NQ down, both ES and YM up. Clear rotation out of growth."
    direction = "SHORT"
    timeframe = "5m"
    htf_required = "1h"
    metadata = _base_metadata(
        thesis=(
            "When NQ is down while ES and YM are both up, capital is rotating "
            "out of tech into broader/value names. This is a relative weakness "
            "signal — sellers are targeting NQ specifically. Short NQ on the "
            "next 5m FVG bounce."
        ),
        tier=1,
        instruments=["NQ", "MNQ"],
        tags=["rotation", "tech-weakness", "high-conviction"],
    )

    def detect(self, mtf, correlation, context, instrument):
        snap = _correlation_snapshot(correlation)
        if not snap:
            return None
        nq, es, ym = snap
        if not (_is_down(nq) and _is_up(es) and _is_up(ym)):
            return None
        if mtf.structure("1h") == "bullish":
            return None
        ltf = mtf.engine_for("5m")
        entry, stop = _find_short_entry(ltf)
        if not entry:
            return None
        return self._build_signal(
            mtf=mtf, direction="SHORT",
            entry=entry, stop=stop, instrument=instrument,
            reason=f"Rotation OUT OF tech: {_format_correlation(nq, es, ym)}",
            confidence_base=80,
        )


# =====================================================================
# TIER 2 — NQ LEADING (NQ moving, others lagging in same direction)
# =====================================================================

class NQLeadingUp(BaseSetup):
    """
    NQ moving up clearly, ES and YM mildly mixed (flat or slightly down,
    but NOT both clearly down — that would be Rotation Into Tech).
    """
    name = "NQ Leading Up — Long NQ Momentum"
    description = "NQ up, others not yet participating. Tech-led momentum."
    direction = "LONG"
    timeframe = "5m"
    htf_required = "1h"
    metadata = _base_metadata(
        thesis=(
            "When NQ leads ES/YM higher, tech is the dominant intraday driver. "
            "Money flow favours growth. Often ES/YM follow within 30-60 min, "
            "but the NQ trade is the cleanest expression. Long NQ on a 5m FVG "
            "pullback while NQ holds the lead."
        ),
        tier=2,
        instruments=["NQ", "MNQ"],
        tags=["momentum", "tech-leading"],
    )

    def detect(self, mtf, correlation, context, instrument):
        snap = _correlation_snapshot(correlation)
        if not snap:
            return None
        nq, es, ym = snap
        # NQ clearly up
        if not _is_up(nq):
            return None
        # Others flat or mildly down (NOT both clearly down — that's rotation)
        if not (_is_neutral_or_down(es) and _is_neutral_or_down(ym)):
            return None
        # Don't fight HTF
        if mtf.structure("1h") == "bearish":
            return None
        ltf = mtf.engine_for("5m")
        entry, stop = _find_long_entry(ltf)
        if not entry:
            return None
        return self._build_signal(
            mtf=mtf, direction="LONG",
            entry=entry, stop=stop, instrument=instrument,
            reason=f"NQ leading up: {_format_correlation(nq, es, ym)}",
            confidence_base=78,
        )


class NQLeadingDown(BaseSetup):
    """NQ moving down clearly, ES and YM mildly mixed (flat or slightly up)."""
    name = "NQ Leading Down — Short NQ Momentum"
    description = "NQ down, others not yet participating. Tech-led selling."
    direction = "SHORT"
    timeframe = "5m"
    htf_required = "1h"
    metadata = _base_metadata(
        thesis=(
            "When NQ leads ES/YM lower, tech is being sold first — often a "
            "warning that broader weakness is coming. Short NQ on a 5m FVG "
            "bounce. ES/YM frequently catch down within an hour."
        ),
        tier=2,
        instruments=["NQ", "MNQ"],
        tags=["momentum", "tech-leading"],
    )

    def detect(self, mtf, correlation, context, instrument):
        snap = _correlation_snapshot(correlation)
        if not snap:
            return None
        nq, es, ym = snap
        if not _is_down(nq):
            return None
        if not (_is_neutral_or_up(es) and _is_neutral_or_up(ym)):
            return None
        if mtf.structure("1h") == "bullish":
            return None
        ltf = mtf.engine_for("5m")
        entry, stop = _find_short_entry(ltf)
        if not entry:
            return None
        return self._build_signal(
            mtf=mtf, direction="SHORT",
            entry=entry, stop=stop, instrument=instrument,
            reason=f"NQ leading down: {_format_correlation(nq, es, ym)}",
            confidence_base=78,
        )


# =====================================================================
# TIER 3 — NQ LAGGING (others moving, NQ flat — catch-up trade)
# =====================================================================

class NQLaggingUp(BaseSetup):
    """
    ES and YM both up, NQ flat. NQ catch-up trade.
    Requires H1 bullish so we're trading WITH the broader trend.
    """
    name = "NQ Lagging Up — Long NQ Catch-up"
    description = "ES + YM up but NQ hasn't moved. Bet NQ catches up."
    direction = "LONG"
    timeframe = "5m"
    htf_required = "1h"
    metadata = _base_metadata(
        thesis=(
            "When ES and YM are up but NQ is flat, the broad market is rallying "
            "without tech. Historically NQ catches up within 30-60 minutes if "
            "H1 trend is bullish. We enter long NQ on the nearest unmitigated "
            "5m FVG, expecting institutional buyers to step in."
        ),
        tier=3,
        instruments=["NQ", "MNQ"],
        tags=["catch-up", "mean-reversion"],
    )

    def detect(self, mtf, correlation, context, instrument):
        snap = _correlation_snapshot(correlation)
        if not snap:
            return None
        nq, es, ym = snap
        # Both ES and YM clearly up
        if not (_is_up(es) and _is_up(ym)):
            return None
        # NQ flat or mildly down (but NOT clearly down — that's Rotation Out)
        if not _is_neutral_or_down(nq):
            return None
        # MUST have H1 bullish — we're betting on follow-through
        if mtf.structure("1h") != "bullish":
            return None
        ltf = mtf.engine_for("5m")
        entry, stop = _find_long_entry(ltf)
        if not entry:
            return None
        return self._build_signal(
            mtf=mtf, direction="LONG",
            entry=entry, stop=stop, instrument=instrument,
            reason=f"NQ lagging the rally: {_format_correlation(nq, es, ym)}",
            confidence_base=72,
        )


class NQLaggingDown(BaseSetup):
    """ES and YM both down, NQ flat. NQ catch-down trade."""
    name = "NQ Lagging Down — Short NQ Catch-down"
    description = "ES + YM down but NQ holding. Bet NQ catches down."
    direction = "SHORT"
    timeframe = "5m"
    htf_required = "1h"
    metadata = _base_metadata(
        thesis=(
            "When ES and YM are down but NQ is flat, the broad market is selling "
            "without tech weakness yet. NQ usually catches down if H1 is bearish, "
            "as systematic selling rotates into all index components. Short NQ "
            "on the nearest unmitigated 5m bearish FVG."
        ),
        tier=3,
        instruments=["NQ", "MNQ"],
        tags=["catch-down", "mean-reversion"],
    )

    def detect(self, mtf, correlation, context, instrument):
        snap = _correlation_snapshot(correlation)
        if not snap:
            return None
        nq, es, ym = snap
        if not (_is_down(es) and _is_down(ym)):
            return None
        if not _is_neutral_or_up(nq):
            return None
        if mtf.structure("1h") != "bearish":
            return None
        ltf = mtf.engine_for("5m")
        entry, stop = _find_short_entry(ltf)
        if not entry:
            return None
        return self._build_signal(
            mtf=mtf, direction="SHORT",
            entry=entry, stop=stop, instrument=instrument,
            reason=f"NQ lagging the sell-off: {_format_correlation(nq, es, ym)}",
            confidence_base=72,
        )


# =====================================================================
# TIER 4 — ES FALLBACK (only when NQ is genuinely not part of the move)
# =====================================================================

class ESLeadingUpNQOut(BaseSetup):
    """
    ES leading up, YM following, NQ flat. NQ catch-up isn't materialising.
    Last-resort long ES (lower priority than any NQ trade).
    """
    name = "ES Leading Up (NQ Out) — Long ES"
    description = "ES + YM up, NQ stays flat. Catch ES instead of waiting for NQ."
    direction = "LONG"
    timeframe = "5m"
    htf_required = "1h"
    metadata = _base_metadata(
        thesis=(
            "When ES leads with YM following but NQ refuses to participate AND "
            "H1 is neutral (no clear trend), the NQ catch-up bet is too risky. "
            "We pivot to ES directly. If H1 were bullish, NQLaggingUp would "
            "fire instead — that's the higher-priority NQ trade. Lowest-tier "
            "fallback for when NQ truly isn't an option."
        ),
        tier=4,
        instruments=["ES", "MES"],
        tags=["fallback", "broad-market"],
    )

    def detect(self, mtf, correlation, context, instrument):
        snap = _correlation_snapshot(correlation)
        if not snap:
            return None
        nq, es, ym = snap
        # ES clearly up
        if not _is_up(es):
            return None
        # YM at least mildly up (validates ES leadership)
        if ym <= NEUTRAL_PCT:
            return None
        # NQ truly flat — not participating
        if not _is_flat(nq):
            return None
        # ONLY fire on neutral H1. Bullish H1 → NQLaggingUp claims this case
        # (NQ catch-up is the higher-priority trade). Bearish H1 → no trade.
        if mtf.structure("1h") != "neutral":
            return None
        ltf = mtf.engine_for("5m")
        entry, stop = _find_long_entry(ltf)
        if not entry:
            return None
        return self._build_signal(
            mtf=mtf, direction="LONG",
            entry=entry, stop=stop, instrument=instrument,
            reason=f"ES leading, NQ not participating: "
                   f"{_format_correlation(nq, es, ym)}",
            confidence_base=70,
        )


class ESLeadingDownNQOut(BaseSetup):
    """ES leading down, YM following, NQ flat. Last-resort short ES."""
    name = "ES Leading Down (NQ Out) — Short ES"
    description = "ES + YM down, NQ stays flat. Short ES instead of waiting for NQ."
    direction = "SHORT"
    timeframe = "5m"
    htf_required = "1h"
    metadata = _base_metadata(
        thesis=(
            "When ES leads down with YM confirming but NQ refuses to break AND "
            "H1 is neutral, the NQ catch-down bet won't materialise. We short "
            "ES directly. If H1 were bearish, NQLaggingDown would fire instead "
            "as the higher-priority NQ trade. Lowest-tier fallback."
        ),
        tier=4,
        instruments=["ES", "MES"],
        tags=["fallback", "broad-market"],
    )

    def detect(self, mtf, correlation, context, instrument):
        snap = _correlation_snapshot(correlation)
        if not snap:
            return None
        nq, es, ym = snap
        if not _is_down(es):
            return None
        if ym >= -NEUTRAL_PCT:
            return None
        if not _is_flat(nq):
            return None
        # ONLY fire on neutral H1. Bearish H1 → NQLaggingDown claims this case
        # (NQ catch-down is the higher-priority trade). Bullish H1 → no trade.
        if mtf.structure("1h") != "neutral":
            return None
        ltf = mtf.engine_for("5m")
        entry, stop = _find_short_entry(ltf)
        if not entry:
            return None
        return self._build_signal(
            mtf=mtf, direction="SHORT",
            entry=entry, stop=stop, instrument=instrument,
            reason=f"ES leading down, NQ not participating: "
                   f"{_format_correlation(nq, es, ym)}",
            confidence_base=70,
        )


# =====================================================================
# TIER 5 — YM FALLBACK (rare value-only moves, lowest priority)
# =====================================================================

class YMValueRallyOnly(BaseSetup):
    """
    YM up alone. NQ and ES both flat or mildly weak.
    Indicates value/cyclical bid (rates lower, oil up, defensive flow).
    """
    name = "YM Value Rally Only — Long YM"
    description = "YM rallies alone while NQ and ES sit out. Pure value bid."
    direction = "LONG"
    timeframe = "5m"
    htf_required = "1h"
    metadata = _base_metadata(
        thesis=(
            "When only YM rallies — NQ and ES both flat — the move is purely "
            "value/cyclical. Often driven by rates, oil, or defensive rotation. "
            "Rare setup but clean when it occurs. Long YM on nearest 5m FVG."
        ),
        tier=5,
        instruments=["YM", "MYM"],
        tags=["fallback", "value-rotation", "rare"],
    )

    def detect(self, mtf, correlation, context, instrument):
        snap = _correlation_snapshot(correlation)
        if not snap:
            return None
        nq, es, ym = snap
        if not _is_up(ym):
            return None
        # Both NQ and ES must be truly flat (not part of the move)
        if not (_is_flat(nq) and _is_flat(es)):
            return None
        if mtf.structure("1h") == "bearish":
            return None
        ltf = mtf.engine_for("5m")
        entry, stop = _find_long_entry(ltf)
        if not entry:
            return None
        return self._build_signal(
            mtf=mtf, direction="LONG",
            entry=entry, stop=stop, instrument=instrument,
            reason=f"YM-only rally: {_format_correlation(nq, es, ym)}",
            confidence_base=65,
        )


class YMValueDeclineOnly(BaseSetup):
    """YM down alone. Pure cyclical/value weakness — rare."""
    name = "YM Value Decline Only — Short YM"
    description = "YM falls alone while NQ and ES sit out. Cyclical weakness."
    direction = "SHORT"
    timeframe = "5m"
    htf_required = "1h"
    metadata = _base_metadata(
        thesis=(
            "When only YM declines — NQ and ES both flat — the move is purely "
            "cyclical weakness. Often industrials/financials specific. Short YM "
            "on nearest 5m bearish FVG. Rare and lowest priority."
        ),
        tier=5,
        instruments=["YM", "MYM"],
        tags=["fallback", "value-weakness", "rare"],
    )

    def detect(self, mtf, correlation, context, instrument):
        snap = _correlation_snapshot(correlation)
        if not snap:
            return None
        nq, es, ym = snap
        if not _is_down(ym):
            return None
        if not (_is_flat(nq) and _is_flat(es)):
            return None
        if mtf.structure("1h") == "bullish":
            return None
        ltf = mtf.engine_for("5m")
        entry, stop = _find_short_entry(ltf)
        if not entry:
            return None
        return self._build_signal(
            mtf=mtf, direction="SHORT",
            entry=entry, stop=stop, instrument=instrument,
            reason=f"YM-only decline: {_format_correlation(nq, es, ym)}",
            confidence_base=65,
        )
