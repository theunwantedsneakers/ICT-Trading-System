"""
ict_engine.py
=============
Core ICT detection engine with v2 enhancements:
  - Volume-profile aware (only signals during active windows)
  - Economic calendar aware (blackout around NFP/CPI/FOMC/PPI)
  - Relative-volume confirmation
  - Confidence scoring with volume & news context

Single file keeps it simple. Three classes:
  - VolumeProfile    → is this bar in an active window? what's the window multiplier?
  - EconomicCalendar → are we near a high-impact release? how long to blackout?
  - ICTEngine        → the brain. takes candles, emits TradingSignals.
"""

from __future__ import annotations
import json
import math
import statistics
from dataclasses import dataclass, field, asdict
from datetime import datetime, date, time, timedelta
from typing import List, Dict, Optional, Tuple
from zoneinfo import ZoneInfo


# =====================================================================
# DATA CLASSES
# =====================================================================

@dataclass
class Candle:
    """OHLCV bar. `timestamp` must be timezone-aware (UTC or ET)."""
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int

    @property
    def range(self) -> float:
        return self.high - self.low

    @property
    def body(self) -> float:
        return abs(self.close - self.open)

    @property
    def is_bull(self) -> bool:
        return self.close > self.open

    @property
    def is_bear(self) -> bool:
        return self.close < self.open


@dataclass
class OrderBlock:
    level_high: float
    level_low: float
    kind: str            # 'bullish' | 'bearish'
    formed_at: datetime
    index: int
    tested: bool = False


@dataclass
class FairValueGap:
    top: float
    bottom: float
    kind: str            # 'bullish' | 'bearish'
    formed_at: datetime
    index: int
    mitigation: str = "open"   # 'open' | 'partial' | 'full'


@dataclass
class TradingSignal:
    signal_id: str
    timestamp: datetime
    instrument: str
    direction: str       # 'LONG' | 'SHORT'
    setup_type: str
    confidence: float
    entry: float
    stop: float
    targets: List[Dict]
    risk_points: float
    session_window: str
    in_news_blackout: bool
    near_news_event: Optional[str]
    relative_volume: float
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict:
        d = asdict(self)
        d["timestamp"] = self.timestamp.isoformat()
        return d


# =====================================================================
# VOLUME PROFILE - session-of-day awareness
# =====================================================================

class VolumeProfile:
    """Determines whether a timestamp sits in an active trading window."""

    def __init__(self, config: Dict):
        self.cfg = config["volume_profile"]
        self.tz = ZoneInfo(self.cfg["timezone"])
        self.windows = self.cfg["windows"]

    def _to_et(self, ts: datetime) -> datetime:
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=ZoneInfo("UTC"))
        return ts.astimezone(self.tz)

    def get_window(self, ts: datetime) -> Dict:
        """Returns the window dict that contains this timestamp."""
        et = self._to_et(ts)
        mins = et.hour * 60 + et.minute

        for w in self.windows:
            start_h, start_m = map(int, w["start"].split(":"))
            end_h, end_m = map(int, w["end"].split(":"))
            start = start_h * 60 + start_m
            end = end_h * 60 + end_m

            # Windows that cross midnight (e.g. 18:00 → 02:00)
            if end < start:
                if mins >= start or mins < end:
                    return w
            else:
                if start <= mins < end:
                    return w

        return {"name": "unknown", "trade_allowed": False, "confidence_multiplier": 0.3}

    def is_tradable(self, ts: datetime) -> bool:
        return self.get_window(ts).get("trade_allowed", False)

    def multiplier(self, ts: datetime) -> float:
        return self.get_window(ts).get("confidence_multiplier", 0.5)

    def relative_volume(self, candles: List[Candle], idx: int,
                        lookback: int = 20) -> float:
        """Current candle volume / average of last N candles."""
        if idx < lookback:
            return 1.0
        avg = statistics.mean(c.volume for c in candles[idx - lookback:idx])
        if avg == 0:
            return 1.0
        return candles[idx].volume / avg


# =====================================================================
# ECONOMIC CALENDAR - news blackout awareness
# =====================================================================

class EconomicCalendar:
    """
    Knows about recurring events (NFP first Friday, CPI mid-month, etc.)
    plus any explicit event list you pass in (e.g. from Finnhub/FRED API).
    """

    def __init__(self, config: Dict, explicit_events: Optional[List[Dict]] = None):
        self.cfg = config["economic_calendar"]
        self.tz = ZoneInfo(self.cfg["timezone"])
        self.blackout = self.cfg["blackout_rules"]
        self.fomc_dates = self.cfg.get("fomc_2026_confirmed_dates", [])
        self.explicit = explicit_events or []

    def _to_et(self, ts: datetime) -> datetime:
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=ZoneInfo("UTC"))
        return ts.astimezone(self.tz)

    # ---------- rule-based event generation ----------
    def _first_friday(self, year: int, month: int) -> date:
        d = date(year, month, 1)
        while d.weekday() != 4:  # Friday
            d += timedelta(days=1)
        return d

    def _last_friday(self, year: int, month: int) -> date:
        if month == 12:
            next_first = date(year + 1, 1, 1)
        else:
            next_first = date(year, month + 1, 1)
        d = next_first - timedelta(days=1)
        while d.weekday() != 4:
            d -= timedelta(days=1)
        return d

    def events_for_day(self, day: date) -> List[Dict]:
        """Return all high-impact events expected on this calendar day."""
        events: List[Dict] = []

        # NFP: first Friday
        if day == self._first_friday(day.year, day.month):
            events.append({
                "name": "Non-Farm Payrolls (NFP)",
                "tier": 1,
                "time": "08:30",
                "source": "BLS"
            })

        # Core PCE: last Friday approximation (off by a day sometimes)
        if day == self._last_friday(day.year, day.month):
            events.append({
                "name": "Core PCE",
                "tier": 1,
                "time": "08:30",
                "source": "BEA"
            })

        # CPI: typically 10th-15th (Tue-Thu). Approximate: 2nd Wednesday.
        # Refine via explicit calendar API for production.
        second_wed = [d for d in range(8, 15)
                      if date(day.year, day.month, d).weekday() == 2]
        if second_wed and day.day == second_wed[0]:
            events.append({
                "name": "CPI (Consumer Price Index)",
                "tier": 1,
                "time": "08:30",
                "source": "BLS"
            })

        # PPI: day after CPI (Thursday after 2nd Wed)
        if second_wed and day.day == second_wed[0] + 1:
            events.append({
                "name": "PPI (Producer Price Index)",
                "tier": 2,
                "time": "08:30",
                "source": "BLS"
            })

        # Weekly jobless claims: every Thursday
        if day.weekday() == 3:
            events.append({
                "name": "Initial Jobless Claims",
                "tier": 3,
                "time": "08:30",
                "source": "DOL"
            })

        # FOMC from explicit 2026 list
        for f in self.fomc_dates:
            if f["date"] == day.isoformat():
                events.append({
                    "name": "FOMC Statement",
                    "tier": 1,
                    "time": f["statement_time"],
                    "source": "Federal Reserve",
                    "press_conference_time": f.get("press_conference_time"),
                    "has_SEP": f.get("has_SEP", False)
                })

        # Any explicit events from a live API
        for e in self.explicit:
            if e.get("date") == day.isoformat():
                events.append(e)

        return events

    def is_in_blackout(self, ts: datetime) -> Tuple[bool, Optional[str]]:
        """Returns (is_blackout, event_name_or_None)."""
        et = self._to_et(ts)
        events = self.events_for_day(et.date())

        for e in events:
            ev_h, ev_m = map(int, e["time"].split(":"))
            ev_dt = et.replace(hour=ev_h, minute=ev_m, second=0, microsecond=0)

            if e["tier"] == 1:
                before = timedelta(minutes=self.blackout["tier_one_before_minutes"])
                after = timedelta(minutes=self.blackout["tier_one_after_minutes"])
            else:
                before = timedelta(minutes=self.blackout["default_before_minutes"])
                after = timedelta(minutes=self.blackout["default_after_minutes"])

            if ev_dt - before <= et <= ev_dt + after:
                return True, e["name"]

            # FOMC has extended afternoon blackout
            if e["name"] == "FOMC Statement":
                fomc_rule = self.cfg.get("fomc_blackout_rule", {})
                if fomc_rule and not fomc_rule.get("full_day_blackout", False):
                    sh, sm = map(int, fomc_rule["blackout_start_time"].split(":"))
                    eh, em = map(int, fomc_rule["blackout_end_time"].split(":"))
                    start = et.replace(hour=sh, minute=sm, second=0, microsecond=0)
                    end = et.replace(hour=eh, minute=em, second=0, microsecond=0)
                    if start <= et <= end:
                        return True, "FOMC Statement (afternoon blackout)"

        return False, None

    def next_event(self, ts: datetime, horizon_hours: int = 24) -> Optional[Dict]:
        """What's the next high-impact event within `horizon_hours`?"""
        et = self._to_et(ts)
        for hours_ahead in range(horizon_hours):
            probe = et + timedelta(hours=hours_ahead)
            events = self.events_for_day(probe.date())
            for e in events:
                ev_h, ev_m = map(int, e["time"].split(":"))
                ev_dt = probe.replace(hour=ev_h, minute=ev_m, second=0, microsecond=0)
                if ev_dt > et:
                    return {**e, "minutes_until": int((ev_dt - et).total_seconds() / 60)}
        return None


# =====================================================================
# ICT ENGINE - the brain
# =====================================================================

class ICTEngine:
    """
    Usage:
        engine = ICTEngine(config)
        engine.load(candles)                  # list[Candle]
        signals = engine.find_signals('NQ')
    """

    def __init__(self, config: Dict):
        self.cfg = config
        self.volume = VolumeProfile(config)
        self.calendar = EconomicCalendar(config)
        self.candles: List[Candle] = []
        self.order_blocks: List[OrderBlock] = []
        self.fvgs: List[FairValueGap] = []

    def load(self, candles: List[Candle]) -> None:
        self.candles = candles
        self.order_blocks = []
        self.fvgs = []

    # ---------- indicators ----------
    def atr(self, period: int = 14) -> List[float]:
        out: List[float] = []
        for i, c in enumerate(self.candles):
            if i == 0:
                out.append(c.range)
                continue
            prev = self.candles[i - 1].close
            tr = max(c.high - c.low, abs(c.high - prev), abs(c.low - prev))
            if i < period:
                out.append(tr)
            else:
                window = []
                for j in range(i - period + 1, i + 1):
                    cc = self.candles[j]
                    pc = self.candles[j - 1].close
                    window.append(max(cc.high - cc.low,
                                      abs(cc.high - pc),
                                      abs(cc.low - pc)))
                out.append(statistics.mean(window))
        return out

    def sma(self, period: int) -> List[Optional[float]]:
        out: List[Optional[float]] = []
        for i in range(len(self.candles)):
            if i < period:
                out.append(None)
            else:
                out.append(statistics.mean(
                    c.close for c in self.candles[i - period:i]))
        return out

    def swings(self, lookback: int = 5) -> Dict[str, List[Dict]]:
        highs, lows = [], []
        for i in range(lookback, len(self.candles) - lookback):
            c = self.candles[i]
            window = self.candles[i - lookback:i + lookback + 1]
            if c.high == max(w.high for w in window):
                highs.append({"price": c.high, "index": i, "ts": c.timestamp})
            if c.low == min(w.low for w in window):
                lows.append({"price": c.low, "index": i, "ts": c.timestamp})
        return {"highs": highs, "lows": lows}

    def market_structure(self) -> str:
        """
        Returns 'bullish' | 'bearish' | 'neutral'.

        Primary signal: classic ICT swing-based HH/HL or LH/LL.
        Fallback: when swings are mixed or sparse (common on higher TFs with
        shorter histories), use the slope of recent vs prior closes.
        """
        s = self.swings()
        if len(s["highs"]) >= 2 and len(s["lows"]) >= 2:
            hh = s["highs"][-1]["price"] > s["highs"][-2]["price"]
            hl = s["lows"][-1]["price"] > s["lows"][-2]["price"]
            lh = s["highs"][-1]["price"] < s["highs"][-2]["price"]
            ll = s["lows"][-1]["price"] < s["lows"][-2]["price"]
            if hh and hl: return "bullish"
            if lh and ll: return "bearish"
            # mixed (e.g. HH+LL after a sweep) → fall through to slope check

        # Slope fallback — last N closes vs prior N closes
        n = min(10, len(self.candles) // 4)
        if len(self.candles) >= n * 2 and n >= 3:
            recent = statistics.mean(c.close for c in self.candles[-n:])
            prior = statistics.mean(c.close for c in self.candles[-2*n:-n])
            diff_pct = (recent - prior) / prior * 100
            # 0.15% threshold filters out chop
            if diff_pct > 0.15: return "bullish"
            if diff_pct < -0.15: return "bearish"
        return "neutral"

    # ---------- structure detection ----------
    def detect_order_blocks(self) -> None:
        if len(self.candles) < 20: return
        avg_range = statistics.mean(c.range for c in self.candles[-20:])
        obs: List[OrderBlock] = []
        for i in range(3, len(self.candles) - 1):
            c = self.candles[i]
            if c.range < avg_range * 1.5:
                continue
            prev = self.candles[i - 3:i]
            if c.is_bull and any(p.is_bear for p in prev):
                obs.append(OrderBlock(c.high, c.low, "bullish", c.timestamp, i))
            elif c.is_bear and any(p.is_bull for p in prev):
                obs.append(OrderBlock(c.high, c.low, "bearish", c.timestamp, i))
        self.order_blocks = obs

    def detect_fvgs(self) -> None:
        fvgs: List[FairValueGap] = []
        for i in range(2, len(self.candles)):
            c1, c2, c3 = self.candles[i - 2], self.candles[i - 1], self.candles[i]
            if c2.low > c1.high:   # bullish FVG
                fvgs.append(FairValueGap(c2.low, c1.high, "bullish",
                                         c3.timestamp, i))
            elif c2.high < c1.low:  # bearish FVG
                fvgs.append(FairValueGap(c1.low, c2.high, "bearish",
                                         c3.timestamp, i))

        # mitigation check
        for fvg in fvgs:
            for j in range(fvg.index + 1, len(self.candles)):
                k = self.candles[j]
                if fvg.kind == "bullish":
                    if k.low <= fvg.bottom:
                        fvg.mitigation = "full"; break
                    if k.low < fvg.top:
                        fvg.mitigation = "partial"
                else:
                    if k.high >= fvg.top:
                        fvg.mitigation = "full"; break
                    if k.high > fvg.bottom:
                        fvg.mitigation = "partial"
        self.fvgs = fvgs

    # ---------- scoring ----------
    def _score(self, factors: Dict[str, bool],
               window_mult: float, rel_vol: float) -> Tuple[float, List[str]]:
        scoring = self.cfg["confidence_scoring_v2"]
        notes: List[str] = []
        base = 0.0
        for comp in scoring["components"]:
            f = comp["factor"]
            present = factors.get(f, False)
            if comp.get("required") and not present:
                return 0.0, [f"BLOCKED: required factor missing → {f}"]
            if present:
                base += comp["points"]
                notes.append(f"+{comp['points']} {f}")
        final = base * window_mult
        notes.append(f"×{window_mult:.2f} window multiplier")
        notes.append(f"relative volume: {rel_vol:.2f}x")
        return final, notes

    # ---------- targets & stops ----------
    def _targets(self, entry: float, stop: float,
                 direction: str) -> List[Dict]:
        r = abs(entry - stop)
        sign = 1 if direction == "LONG" else -1
        exits = [25, 25, 25, 25]
        ratios = [1, 2, 3, 5]
        return [
            {"level": round(entry + sign * r * x, 2),
             "ratio": f"{x}:1",
             "exit_pct": p}
            for x, p in zip(ratios, exits)
        ]

    # ---------- main signal loop ----------
    def find_signals(self, instrument: str) -> List[TradingSignal]:
        if len(self.candles) < 50:
            return []
        self.detect_order_blocks()
        self.detect_fvgs()

        struct = self.market_structure()
        ma50 = self.sma(50)
        ma200 = self.sma(200)
        atr = self.atr()

        last = self.candles[-1]
        last_idx = len(self.candles) - 1
        price = last.close

        # volume + news context for the most recent bar
        window = self.volume.get_window(last.timestamp)
        window_mult = window.get("confidence_multiplier", 0.5)
        in_window = window.get("trade_allowed", False)
        rel_vol = self.volume.relative_volume(self.candles, last_idx)
        vol_min = self.cfg["volume_profile"]["relative_volume_filter"][
            "min_ratio_for_entry"]
        vol_ok = rel_vol >= vol_min

        blackout, event_name = self.calendar.is_in_blackout(last.timestamp)
        next_evt = self.calendar.next_event(last.timestamp, 4)

        signals: List[TradingSignal] = []
        min_score = self.cfg["confidence_scoring_v2"]["minimum_score_to_alert"]

        # ------- BULLISH setups -------
        if struct == "bullish":
            for fvg in self.fvgs:
                if fvg.kind != "bullish" or fvg.mitigation == "full":
                    continue
                if abs(price - fvg.bottom) > atr[-1] * 2.5:
                    continue

                stop = fvg.bottom - atr[-1]
                entry = fvg.bottom
                factors = {
                    "market_structure_aligned": True,
                    "fair_value_gap_present": True,
                    "order_block_present": any(
                        ob.kind == "bullish"
                        and abs(entry - ob.level_high) < atr[-1] * 3
                        for ob in self.order_blocks),
                    "ma50_ma200_alignment": (ma50[-1] and ma200[-1]
                                             and ma50[-1] > ma200[-1]),
                    "relative_volume_above_threshold": vol_ok,
                    "in_active_volume_window": in_window,
                    "not_in_news_blackout": not blackout,
                    "liquidity_grab_visible": False
                }
                score, notes = self._score(factors, window_mult, rel_vol)
                if score < min_score: continue

                signals.append(TradingSignal(
                    signal_id=f"BULL_FVG_{fvg.index}_{last.timestamp.strftime('%H%M')}",
                    timestamp=last.timestamp,
                    instrument=instrument,
                    direction="LONG",
                    setup_type="Bullish FVG Entry",
                    confidence=round(score, 1),
                    entry=entry,
                    stop=round(stop, 2),
                    targets=self._targets(entry, stop, "LONG"),
                    risk_points=round(entry - stop, 2),
                    session_window=window["name"],
                    in_news_blackout=blackout,
                    near_news_event=(f"{next_evt['name']} in "
                                     f"{next_evt['minutes_until']}m"
                                     if next_evt else None),
                    relative_volume=round(rel_vol, 2),
                    notes=notes
                ))

            for ob in self.order_blocks:
                if ob.kind != "bullish":
                    continue
                if abs(price - ob.level_high) > atr[-1] * 3:
                    continue
                entry = ob.level_high
                stop = ob.level_low - atr[-1]
                factors = {
                    "market_structure_aligned": True,
                    "order_block_present": True,
                    "fair_value_gap_present": any(
                        f.kind == "bullish"
                        and f.mitigation != "full"
                        and f.bottom <= price <= f.top + atr[-1]
                        for f in self.fvgs),
                    "ma50_ma200_alignment": (ma50[-1] and ma200[-1]
                                             and ma50[-1] > ma200[-1]),
                    "relative_volume_above_threshold": vol_ok,
                    "in_active_volume_window": in_window,
                    "not_in_news_blackout": not blackout,
                    "liquidity_grab_visible": False
                }
                score, notes = self._score(factors, window_mult, rel_vol)
                if score < min_score: continue

                signals.append(TradingSignal(
                    signal_id=f"BULL_OB_{ob.index}_{last.timestamp.strftime('%H%M')}",
                    timestamp=last.timestamp,
                    instrument=instrument,
                    direction="LONG",
                    setup_type="Bullish Order Block Retest",
                    confidence=round(score, 1),
                    entry=entry,
                    stop=round(stop, 2),
                    targets=self._targets(entry, stop, "LONG"),
                    risk_points=round(entry - stop, 2),
                    session_window=window["name"],
                    in_news_blackout=blackout,
                    near_news_event=(f"{next_evt['name']} in "
                                     f"{next_evt['minutes_until']}m"
                                     if next_evt else None),
                    relative_volume=round(rel_vol, 2),
                    notes=notes
                ))

        # ------- BEARISH setups -------
        if struct == "bearish":
            for fvg in self.fvgs:
                if fvg.kind != "bearish" or fvg.mitigation == "full":
                    continue
                if abs(price - fvg.top) > atr[-1] * 2.5:
                    continue
                entry = fvg.top
                stop = fvg.top + atr[-1]
                factors = {
                    "market_structure_aligned": True,
                    "fair_value_gap_present": True,
                    "order_block_present": any(
                        ob.kind == "bearish"
                        and abs(entry - ob.level_low) < atr[-1] * 3
                        for ob in self.order_blocks),
                    "ma50_ma200_alignment": (ma50[-1] and ma200[-1]
                                             and ma50[-1] < ma200[-1]),
                    "relative_volume_above_threshold": vol_ok,
                    "in_active_volume_window": in_window,
                    "not_in_news_blackout": not blackout,
                    "liquidity_grab_visible": False
                }
                score, notes = self._score(factors, window_mult, rel_vol)
                if score < min_score: continue

                signals.append(TradingSignal(
                    signal_id=f"BEAR_FVG_{fvg.index}_{last.timestamp.strftime('%H%M')}",
                    timestamp=last.timestamp,
                    instrument=instrument,
                    direction="SHORT",
                    setup_type="Bearish FVG Entry",
                    confidence=round(score, 1),
                    entry=entry,
                    stop=round(stop, 2),
                    targets=self._targets(entry, stop, "SHORT"),
                    risk_points=round(stop - entry, 2),
                    session_window=window["name"],
                    in_news_blackout=blackout,
                    near_news_event=(f"{next_evt['name']} in "
                                     f"{next_evt['minutes_until']}m"
                                     if next_evt else None),
                    relative_volume=round(rel_vol, 2),
                    notes=notes
                ))

            for ob in self.order_blocks:
                if ob.kind != "bearish":
                    continue
                if abs(price - ob.level_low) > atr[-1] * 3:
                    continue
                entry = ob.level_low
                stop = ob.level_high + atr[-1]
                factors = {
                    "market_structure_aligned": True,
                    "order_block_present": True,
                    "fair_value_gap_present": any(
                        f.kind == "bearish"
                        and f.mitigation != "full"
                        and f.bottom - atr[-1] <= price <= f.top
                        for f in self.fvgs),
                    "ma50_ma200_alignment": (ma50[-1] and ma200[-1]
                                             and ma50[-1] < ma200[-1]),
                    "relative_volume_above_threshold": vol_ok,
                    "in_active_volume_window": in_window,
                    "not_in_news_blackout": not blackout,
                    "liquidity_grab_visible": False
                }
                score, notes = self._score(factors, window_mult, rel_vol)
                if score < min_score: continue

                signals.append(TradingSignal(
                    signal_id=f"BEAR_OB_{ob.index}_{last.timestamp.strftime('%H%M')}",
                    timestamp=last.timestamp,
                    instrument=instrument,
                    direction="SHORT",
                    setup_type="Bearish Order Block Retest",
                    confidence=round(score, 1),
                    entry=entry,
                    stop=round(stop, 2),
                    targets=self._targets(entry, stop, "SHORT"),
                    risk_points=round(stop - entry, 2),
                    session_window=window["name"],
                    in_news_blackout=blackout,
                    near_news_event=(f"{next_evt['name']} in "
                                     f"{next_evt['minutes_until']}m"
                                     if next_evt else None),
                    relative_volume=round(rel_vol, 2),
                    notes=notes
                ))

        signals.sort(key=lambda s: s.confidence, reverse=True)
        return signals


# =====================================================================
# helper: load config
# =====================================================================

def load_config(path: str = "ict_config_v2.json") -> Dict:
    with open(path, "r") as f:
        return json.load(f)
