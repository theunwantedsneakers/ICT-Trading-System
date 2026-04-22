"""
position_manager.py
===================
Contract-based position sizing, risk/reward calculation, and partial exit levels.

Replaces percentage-only risk with real contract counts and dollar P&L.

Usage:
    from position_manager import PositionManager, PositionPlan

    pm = PositionManager(config)
    plan = pm.build_plan(
        signal=signal,
        instrument="NQ",
        contracts=2,           # explicit contract count
        account_size=50_000,   # optional: for auto-sizing
    )
    print(plan.risk_dollars)   # total dollar risk for this position
    print(plan.targets)        # list of TargetLevel with dollar values
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from typing import List, Optional, Dict, Any
from pathlib import Path


# ─────────────────────────────────────────────────────────────────────────────
# DATA STRUCTURES
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class TargetLevel:
    label: str            # "T1", "T2", "T3", "T5"
    ratio: str            # "1:1", "2:1", "3:1", "5:1"
    price: float          # absolute price level
    points: float         # points from entry
    exit_pct: int         # % of position to exit here
    contracts_out: int    # number of contracts to close
    pnl_points: float     # points gain at this level (gross)
    pnl_dollars: float    # dollar gain at this level (gross, pre-commission)


@dataclass
class PositionPlan:
    """Everything needed to manage one trade from entry to exit."""
    signal_id:        str
    instrument:       str
    direction:        str           # LONG | SHORT
    entry:            float
    stop:             float
    contracts:        int
    point_value:      float         # dollars per point (e.g. NQ=$20)
    tick_size:        float
    tick_value:       float

    # Risk
    risk_points:      float
    risk_dollars:     float         # total dollar risk (all contracts, pre-slip)
    risk_per_contract: float        # dollar risk per contract

    # Breakeven / free-run trigger
    breakeven_price:  float         # entry price (move stop here at free_run_trigger)
    free_run_trigger: float         # price where we move stop to BE (50% of T1)

    # Targets
    targets:          List[TargetLevel] = field(default_factory=list)

    # Trail stop config (filled at construction)
    trail_mode:       str  = "level"  # "level", "atr", "fixed"
    trail_atr_mult:   float = 1.5
    trail_fixed_pts:  float = 10.0

    # Runtime state (updated as trade progresses)
    current_stop:     float = 0.0
    contracts_open:   int   = 0
    status:           str   = "PENDING"  # PENDING→OPEN→FREE_RUN→TRAILING→CLOSED
    realized_pnl_pts: float = 0.0
    realized_pnl_usd: float = 0.0

    def __post_init__(self):
        if self.current_stop == 0.0:
            self.current_stop = self.stop
        if self.contracts_open == 0:
            self.contracts_open = self.contracts

    def to_dict(self) -> Dict:
        d = asdict(self)
        return d

    def summary_line(self) -> str:
        sign = "↑" if self.direction == "LONG" else "↓"
        return (
            f"{sign} {self.instrument} {self.contracts}x  "
            f"entry={self.entry}  stop={self.stop}  "
            f"risk=${self.risk_dollars:.0f}  "
            f"T1={self.targets[0].price if self.targets else '?'}  "
            f"T3={self.targets[2].price if len(self.targets)>2 else '?'}"
        )


# ─────────────────────────────────────────────────────────────────────────────
# POSITION MANAGER
# ─────────────────────────────────────────────────────────────────────────────

class PositionManager:
    """
    Builds PositionPlan objects from signals and manages stop/target state.

    Contract sizing can be:
      - Explicit: pass contracts=N directly
      - Auto:     pass account_size and risk_pct; manager calculates contracts
    """

    # Default contract specs as fallback (real ones in ict_config_v2.json)
    DEFAULT_SPECS = {
        "NQ":  {"tick_size": 0.25, "tick_value": 5.00, "point_value": 20.00},
        "MNQ": {"tick_size": 0.25, "tick_value": 0.50, "point_value":  2.00},
        "ES":  {"tick_size": 0.25, "tick_value": 12.50, "point_value": 50.00},
        "MES": {"tick_size": 0.25, "tick_value": 1.25,  "point_value":  5.00},
        "YM":  {"tick_size": 1.00, "tick_value": 5.00,  "point_value":  5.00},
        "MYM": {"tick_size": 1.00, "tick_value": 0.50,  "point_value":  0.50},
    }

    # Exit schedule: (ratio_label, ratio_multiplier, exit_pct_of_position)
    DEFAULT_EXIT_SCHEDULE = [
        ("T1", 1.0, 25),
        ("T2", 2.0, 25),
        ("T3", 3.0, 25),
        ("T5", 5.0, 25),
    ]

    def __init__(self, config: Dict):
        self.config = config
        specs_cfg = (config
                     .get("backtest_settings", {})
                     .get("contract_specifications", {}))
        self.specs = specs_cfg or self.DEFAULT_SPECS

        rm = config.get("risk_management_v2", config.get("risk_management", {}))
        self.default_risk_pct   = rm.get("risk_per_trade_pct", 1.5) / 100
        self.default_max_cont   = rm.get("max_contracts_per_trade", 5)
        self.commission_rt      = (config
                                   .get("backtest_settings", {})
                                   .get("parameters", {})
                                   .get("commission_per_contract", 2.50))
        self.slippage_ticks     = (config
                                   .get("backtest_settings", {})
                                   .get("parameters", {})
                                   .get("slippage_ticks", 1))

        trail_cfg = config.get("trail_stop", {})
        self.free_run_pct   = trail_cfg.get("free_run_trigger", 0.50)
        self.trail_mode     = trail_cfg.get("trail_mode", "level")
        self.trail_atr_mult = trail_cfg.get("trail_atr_multiple", 1.5)
        self.trail_fixed    = trail_cfg.get("trail_fixed_points", 10.0)

        # Confidence-based contract table (optional)
        self.contracts_by_conf = config.get("risk", {}).get(
            "contract_sizing", {}
        ).get("contract_by_confidence", {})

    # ── spec helpers ─────────────────────────────────────────────────────────

    def spec(self, instrument: str) -> Dict:
        base = instrument.upper()
        return self.specs.get(base, self.DEFAULT_SPECS.get(base, {
            "tick_size": 0.25, "tick_value": 5.0, "point_value": 20.0
        }))

    def point_value(self, instrument: str) -> float:
        return self.spec(instrument)["point_value"]

    def tick_size(self, instrument: str) -> float:
        return self.spec(instrument)["tick_size"]

    def tick_value(self, instrument: str) -> float:
        return self.spec(instrument)["tick_value"]

    # ── contract sizing ───────────────────────────────────────────────────────

    def contracts_from_risk(
        self,
        instrument: str,
        stop_points: float,
        account_size: float,
        risk_pct: Optional[float] = None,
    ) -> int:
        """
        Auto-calculate contracts so that if stop is hit, we lose exactly
        risk_pct% of account.
        """
        rp = risk_pct if risk_pct is not None else self.default_risk_pct
        max_dollar_risk = account_size * rp
        pv = self.point_value(instrument)
        if stop_points <= 0 or pv <= 0:
            return 1
        contracts = int(max_dollar_risk / (stop_points * pv))
        return max(1, min(contracts, self.default_max_cont))

    def contracts_from_confidence(self, confidence: float) -> int:
        """Return contract count based on confidence tier."""
        if not self.contracts_by_conf:
            return 1
        if confidence >= 90:
            return self.contracts_by_conf.get("90-100", 3)
        if confidence >= 80:
            return self.contracts_by_conf.get("80-89", 2)
        return self.contracts_by_conf.get("65-79", 1)

    # ── plan builder ──────────────────────────────────────────────────────────

    def build_plan(
        self,
        signal,              # TradingSignal dataclass
        instrument: str,
        contracts: Optional[int]   = None,
        account_size: Optional[float] = None,
        risk_pct: Optional[float]  = None,
        exit_schedule: Optional[List] = None,
    ) -> PositionPlan:
        """
        Build a full PositionPlan from a TradingSignal.

        Priority for contract count:
          1. explicit `contracts` argument
          2. confidence-based table (if configured)
          3. account-size auto-calc (if account_size provided)
          4. default = 1
        """
        entry     = signal.entry
        stop      = signal.stop
        direction = signal.direction
        risk_pts  = abs(entry - stop)
        sign      = 1 if direction == "LONG" else -1

        sp = self.spec(instrument)
        pv = sp["point_value"]
        ts = sp["tick_size"]
        tv = sp["tick_value"]
        slip_pts = ts * self.slippage_ticks

        # Resolve contract count
        if contracts is not None:
            n = max(1, int(contracts))
        elif self.contracts_by_conf and hasattr(signal, "confidence"):
            n = self.contracts_from_confidence(signal.confidence)
        elif account_size:
            n = self.contracts_from_risk(instrument, risk_pts, account_size, risk_pct)
        else:
            n = 1

        risk_per_contract = risk_pts * pv
        total_risk        = risk_per_contract * n

        # Free-run trigger: price at which we move stop to breakeven
        t1_price = entry + sign * risk_pts * 1.0
        free_run_trigger = entry + sign * risk_pts * self.free_run_pct

        # Build exit levels
        schedule = exit_schedule or self.DEFAULT_EXIT_SCHEDULE
        targets: List[TargetLevel] = []
        remaining = n
        for label, mult, pct in schedule:
            ratio = f"{int(mult)}:1"
            target_pts  = risk_pts * mult
            target_price = round(entry + sign * target_pts, 2)
            gross_pts    = target_pts
            # contracts out for this level
            if label == schedule[-1][0]:
                cont_out = remaining   # last level gets whatever's left
            else:
                cont_out = max(1, round(n * pct / 100))
                cont_out = min(cont_out, remaining)
            remaining -= cont_out
            if remaining < 0:
                remaining = 0
            gross_usd = gross_pts * pv * cont_out - self.commission_rt * cont_out
            targets.append(TargetLevel(
                label=label,
                ratio=ratio,
                price=target_price,
                points=target_pts,
                exit_pct=pct,
                contracts_out=cont_out,
                pnl_points=gross_pts,
                pnl_dollars=gross_usd,
            ))

        return PositionPlan(
            signal_id=signal.signal_id,
            instrument=instrument,
            direction=direction,
            entry=entry,
            stop=stop,
            contracts=n,
            point_value=pv,
            tick_size=ts,
            tick_value=tv,
            risk_points=round(risk_pts, 2),
            risk_dollars=round(total_risk, 2),
            risk_per_contract=round(risk_per_contract, 2),
            breakeven_price=entry,
            free_run_trigger=round(free_run_trigger, 2),
            targets=targets,
            trail_mode=self.trail_mode,
            trail_atr_mult=self.trail_atr_mult,
            trail_fixed_pts=self.trail_fixed,
        )

    # ── stop update helpers ───────────────────────────────────────────────────

    def apply_free_run(self, plan: PositionPlan) -> PositionPlan:
        """Move stop to breakeven. Call when price crosses free_run_trigger."""
        plan.current_stop = plan.breakeven_price
        plan.status = "FREE_RUN"
        return plan

    def apply_trail(
        self,
        plan: PositionPlan,
        current_price: float,
        atr: float = 0.0,
        nearby_level: Optional[float] = None,
    ) -> PositionPlan:
        """
        Update the trailing stop based on trail_mode.

        trail_mode='level'  → trail to nearby_level (HTF OB/FVG) if tighter than current
        trail_mode='atr'    → trail at current_price - (atr * trail_atr_mult)
        trail_mode='fixed'  → trail at current_price - trail_fixed_pts
        """
        sign = 1 if plan.direction == "LONG" else -1

        if plan.trail_mode == "atr" and atr > 0:
            new_stop = current_price - sign * atr * plan.trail_atr_mult
        elif plan.trail_mode == "fixed":
            new_stop = current_price - sign * plan.trail_fixed_pts
        elif plan.trail_mode == "level" and nearby_level is not None:
            new_stop = nearby_level
        else:
            return plan  # no update

        new_stop = round(new_stop, 2)

        # Trail only moves in favour of trade
        if plan.direction == "LONG":
            if new_stop > plan.current_stop:
                plan.current_stop = new_stop
                plan.status = "TRAILING"
        else:
            if new_stop < plan.current_stop:
                plan.current_stop = new_stop
                plan.status = "TRAILING"

        return plan
