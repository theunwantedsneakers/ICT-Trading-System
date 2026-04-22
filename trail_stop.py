"""
trail_stop.py
=============
State machine for managing trailing stops and free-run logic.

States:
  PENDING    → signal exists, not yet filled
  OPEN       → entered, original stop active
  FREE_RUN   → price hit 50% of T1 distance; stop moved to breakeven (risk-free)
  TRAILING   → at least T1 hit; stop trails behind price
  CLOSED     → exit triggered (stop, target, or manual)

Transitions are triggered by calling update(candle) each bar.

Works identically in backtest (feed historical candles) and live (feed live bars).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional, List, Dict, Tuple
from enum import Enum


class TradeState(str, Enum):
    PENDING  = "PENDING"
    OPEN     = "OPEN"
    FREE_RUN = "FREE_RUN"
    TRAILING = "TRAILING"
    CLOSED   = "CLOSED"


@dataclass
class StateEvent:
    """A single state transition recorded for the audit log."""
    timestamp: datetime
    from_state: str
    to_state: str
    trigger: str          # e.g. "FREE_RUN_TRIGGER", "T1_HIT", "STOP_HIT"
    price_at_event: float
    new_stop: Optional[float] = None
    contracts_closed: int = 0
    pnl_points: float = 0.0
    pnl_dollars: float = 0.0
    note: str = ""


@dataclass
class TrailStopManager:
    """
    Manages one live/simulated trade position through its full lifecycle.

    Parameters come directly from a PositionPlan (see position_manager.py).
    """

    # Identity
    signal_id:     str
    instrument:    str
    direction:     str          # "LONG" | "SHORT"

    # Levels
    entry:         float
    initial_stop:  float
    breakeven:     float        # usually = entry
    free_run_trigger: float     # price at which stop moves to BE (50% of T1)
    targets:       List[Dict]   # list of {label, price, contracts_out, pnl_points, pnl_dollars}

    # Contract info
    contracts:     int
    point_value:   float
    tick_size:     float

    # Trail config
    trail_mode:    str   = "level"   # "level", "atr", "fixed"
    trail_atr_mult: float = 1.5
    trail_fixed_pts: float = 10.0

    # Runtime state (mutable)
    state:          TradeState  = TradeState.PENDING
    current_stop:   float       = field(init=False)
    contracts_open: int         = field(init=False)
    realized_pts:   float       = 0.0
    realized_usd:   float       = 0.0
    entry_time:     Optional[datetime] = None
    exit_time:      Optional[datetime] = None
    exit_price:     Optional[float]    = None
    exit_reason:    Optional[str]      = None
    peak_price:     Optional[float]    = None   # highest favourable price seen

    # Audit log
    events: List[StateEvent] = field(default_factory=list)

    def __post_init__(self):
        self.current_stop  = self.initial_stop
        self.contracts_open = self.contracts

    # ── private helpers ───────────────────────────────────────────────────────

    @property
    def _sign(self) -> int:
        return 1 if self.direction == "LONG" else -1

    def _is_favourable(self, price: float) -> bool:
        """True if price moved in our direction."""
        return (self.direction == "LONG" and price > self.entry) or \
               (self.direction == "SHORT" and price < self.entry)

    def _points_from_entry(self, price: float) -> float:
        return (price - self.entry) * self._sign

    def _record(self, ts: datetime, trigger: str, to_state: TradeState,
                price: float, new_stop: Optional[float] = None,
                contracts_closed: int = 0, pts: float = 0.0,
                usd: float = 0.0, note: str = "") -> None:
        self.events.append(StateEvent(
            timestamp=ts,
            from_state=self.state.value,
            to_state=to_state.value,
            trigger=trigger,
            price_at_event=price,
            new_stop=new_stop,
            contracts_closed=contracts_closed,
            pnl_points=pts,
            pnl_dollars=usd,
            note=note,
        ))
        self.state = to_state

    # ── public interface ──────────────────────────────────────────────────────

    def fill(self, ts: datetime, fill_price: Optional[float] = None) -> None:
        """Called when the trade entry is confirmed."""
        self.entry_time = ts
        if fill_price:
            self.entry = fill_price
        self._record(ts, "ENTRY_FILLED", TradeState.OPEN, self.entry,
                     new_stop=self.current_stop)

    def update(
        self,
        ts: datetime,
        high: float,
        low: float,
        close: float,
        atr: float = 0.0,
        nearby_level: Optional[float] = None,  # from HTF OB/FVG analysis
    ) -> Tuple[bool, Optional[str]]:
        """
        Process one candle. Returns (trade_closed, exit_reason).

        Call this for every bar after fill().
        """
        if self.state in (TradeState.PENDING, TradeState.CLOSED):
            return False, None

        # Track peak favourable price
        favourable_price = high if self.direction == "LONG" else low
        if self.peak_price is None or self._points_from_entry(favourable_price) > \
                                      self._points_from_entry(self.peak_price):
            self.peak_price = favourable_price

        # ── 1. Check stop hit first (worst case scenario) ────────────────────
        stop_hit = (self.direction == "LONG"  and low  <= self.current_stop) or \
                   (self.direction == "SHORT" and high >= self.current_stop)
        if stop_hit:
            exit_px = self.current_stop
            pts = (exit_px - self.entry) * self._sign * self.contracts_open
            usd = pts * self.point_value
            self.realized_pts += pts
            self.realized_usd += usd
            self.exit_price  = exit_px
            self.exit_time   = ts
            self.exit_reason = "STOP" if exit_px <= self.entry else "TRAIL_STOP"
            self.contracts_open = 0
            self._record(ts, "STOP_HIT", TradeState.CLOSED, exit_px,
                         contracts_closed=self.contracts,
                         pts=pts, usd=usd)
            return True, self.exit_reason

        # ── 2. Check target hits (high/low) ──────────────────────────────────
        for t in list(self.targets):
            if t["contracts_out"] <= 0:
                continue
            t_price = t["price"]
            t_hit = (self.direction == "LONG"  and high >= t_price) or \
                    (self.direction == "SHORT" and low  <= t_price)
            if not t_hit:
                continue

            # Partial exit
            cont_out = min(t["contracts_out"], self.contracts_open)
            pts = (t_price - self.entry) * self._sign * cont_out
            usd = pts * self.point_value
            self.realized_pts += pts
            self.realized_usd += usd
            t["contracts_out"] = 0    # mark as filled
            self.contracts_open -= cont_out

            self._record(ts, f"{t['label']}_HIT", self.state, t_price,
                         contracts_closed=cont_out, pts=pts, usd=usd,
                         note=f"Partial exit {cont_out} contracts at {t['label']}")

            if self.contracts_open <= 0:
                self.exit_price  = t_price
                self.exit_time   = ts
                self.exit_reason = f"TARGET_{t['label']}"
                self.state = TradeState.CLOSED
                return True, self.exit_reason

        # ── 3. Free-run trigger (stop → breakeven) ───────────────────────────
        if self.state == TradeState.OPEN:
            fr_hit = (self.direction == "LONG"  and high >= self.free_run_trigger) or \
                     (self.direction == "SHORT" and low  <= self.free_run_trigger)
            if fr_hit:
                self.current_stop = self.breakeven
                self._record(ts, "FREE_RUN_TRIGGER", TradeState.FREE_RUN,
                             favourable_price,
                             new_stop=self.current_stop,
                             note=f"Stop moved to breakeven {self.breakeven}")

        # ── 4. Trail stop update ──────────────────────────────────────────────
        if self.state in (TradeState.FREE_RUN, TradeState.TRAILING):
            new_stop = self._calc_trail(close, atr, nearby_level)
            if new_stop is not None:
                improved = (self.direction == "LONG"  and new_stop > self.current_stop) or \
                           (self.direction == "SHORT" and new_stop < self.current_stop)
                if improved:
                    old_stop = self.current_stop
                    self.current_stop = round(new_stop, 2)
                    self._record(ts, "TRAIL_UPDATE", TradeState.TRAILING,
                                 close, new_stop=self.current_stop,
                                 note=f"Trail moved {old_stop}→{self.current_stop}"
                                      f" (mode={self.trail_mode})")

        return False, None

    def _calc_trail(self, price: float, atr: float,
                    nearby_level: Optional[float]) -> Optional[float]:
        sign = self._sign
        if self.trail_mode == "atr" and atr > 0:
            return price - sign * atr * self.trail_atr_mult
        if self.trail_mode == "fixed":
            return price - sign * self.trail_fixed_pts
        if self.trail_mode == "level" and nearby_level is not None:
            return nearby_level
        return None

    # ── summary ───────────────────────────────────────────────────────────────

    def summary(self) -> Dict:
        r = abs(self.entry - self.initial_stop)
        r_mult = round(self.realized_pts / r, 2) if r > 0 else 0.0
        return {
            "signal_id":      self.signal_id,
            "instrument":     self.instrument,
            "direction":      self.direction,
            "state":          self.state.value,
            "contracts":      self.contracts,
            "contracts_open": self.contracts_open,
            "entry":          self.entry,
            "initial_stop":   self.initial_stop,
            "current_stop":   self.current_stop,
            "breakeven":      self.breakeven,
            "peak_price":     self.peak_price,
            "realized_pts":   round(self.realized_pts, 2),
            "realized_usd":   round(self.realized_usd, 2),
            "r_multiple":     r_mult,
            "exit_price":     self.exit_price,
            "exit_reason":    self.exit_reason,
            "entry_time":     self.entry_time.isoformat() if self.entry_time else None,
            "exit_time":      self.exit_time.isoformat()  if self.exit_time  else None,
            "events":         len(self.events),
        }

    def event_log(self) -> List[Dict]:
        return [{
            "ts":              e.timestamp.isoformat(),
            "from":            e.from_state,
            "to":              e.to_state,
            "trigger":         e.trigger,
            "price":           e.price_at_event,
            "new_stop":        e.new_stop,
            "contracts_closed": e.contracts_closed,
            "pnl_pts":         e.pnl_points,
            "pnl_usd":         e.pnl_dollars,
            "note":            e.note,
        } for e in self.events]
