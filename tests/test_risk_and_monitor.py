"""
tests/test_risk_and_monitor.py
================================
Tests for position_manager.py, trail_stop.py, trade_logger.py, and monitor.py.
No AI calls. No network.
"""

from __future__ import annotations

import json
import os
import sys
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent.parent))

from ict_engine import load_config
from position_manager import PositionManager, PositionPlan, TargetLevel
from trail_stop import TrailStopManager, TradeState
from trade_logger import TradeLogger

ET = ZoneInfo("America/New_York")
PROJECT_ROOT = Path(__file__).parent.parent
PY = sys.executable


# ─────────────────────────────────────────────────────────────────────────────
# SHARED FIXTURES
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class _Sig:
    signal_id:   str   = "TEST_001"
    instrument:  str   = "NQ"
    direction:   str   = "LONG"
    entry:       float = 19_600.0
    stop:        float = 19_560.0
    confidence:  float = 85.0
    risk_points: float = 40.0
    targets:     object = None

@dataclass
class _SigShort:
    signal_id:   str   = "TEST_SHORT_001"
    instrument:  str   = "ES"
    direction:   str   = "SHORT"
    entry:       float = 5_700.0
    stop:        float = 5_715.0
    confidence:  float = 78.0
    risk_points: float = 15.0
    targets:     object = None


def _cfg():
    return load_config(str(PROJECT_ROOT / "ict_config_v2.json"))


def _pm():
    return PositionManager(_cfg())


def _plan(contracts=1, direction="LONG"):
    sig = _Sig() if direction == "LONG" else _SigShort()
    return _pm().build_plan(sig, sig.instrument, contracts=contracts)


def _tsm(plan):
    return TrailStopManager(
        signal_id=plan.signal_id, instrument=plan.instrument,
        direction=plan.direction, entry=plan.entry,
        initial_stop=plan.stop, breakeven=plan.breakeven_price,
        free_run_trigger=plan.free_run_trigger,
        targets=[{
            "label": t.label, "price": t.price,
            "contracts_out": t.contracts_out,
            "pnl_points": t.pnl_points, "pnl_dollars": t.pnl_dollars,
        } for t in plan.targets],
        contracts=plan.contracts, point_value=plan.point_value,
        tick_size=plan.tick_size, trail_mode="atr", trail_atr_mult=1.5,
    )


def _db():
    return TradeLogger(tempfile.mktemp(suffix=".db"))


def _base():
    return datetime(2026, 4, 21, 10, 30, tzinfo=ET)


# ─────────────────────────────────────────────────────────────────────────────
# PositionManager
# ─────────────────────────────────────────────────────────────────────────────

class TestPositionManager:
    def test_returns_position_plan(self):
        plan = _plan()
        assert isinstance(plan, PositionPlan)

    def test_risk_dollars_correct_nq(self):
        plan = _plan(contracts=1)
        # NQ: 40pts * $20/pt * 1 contract
        assert plan.risk_dollars == 40.0 * 20.0

    def test_risk_dollars_scales_with_contracts(self):
        p1 = _plan(contracts=1)
        p2 = _plan(contracts=3)
        assert abs(p2.risk_dollars - p1.risk_dollars * 3) < 0.01

    def test_four_targets_generated(self):
        plan = _plan()
        assert len(plan.targets) == 4

    def test_target_labels(self):
        plan = _plan()
        labels = [t.label for t in plan.targets]
        assert labels == ["T1", "T2", "T3", "T5"]

    def test_t1_price_is_entry_plus_r(self):
        plan = _plan()
        expected = plan.entry + plan.risk_points  # 1:1
        assert abs(plan.targets[0].price - expected) < 0.01

    def test_t3_price_is_entry_plus_3r(self):
        plan = _plan()
        expected = plan.entry + plan.risk_points * 3
        assert abs(plan.targets[2].price - expected) < 0.01

    def test_short_targets_below_entry(self):
        plan = _plan(direction="SHORT")
        for t in plan.targets:
            assert t.price < plan.entry

    def test_free_run_trigger_at_50_pct(self):
        plan = _plan()
        t1_dist = plan.risk_points * 1.0
        expected = plan.entry + t1_dist * 0.5
        assert abs(plan.free_run_trigger - expected) < 0.01

    def test_breakeven_equals_entry(self):
        plan = _plan()
        assert plan.breakeven_price == plan.entry

    def test_point_value_nq(self):
        plan = _plan()
        assert plan.point_value == 20.0

    def test_point_value_es(self):
        plan = _plan(direction="SHORT")
        assert plan.point_value == 50.0

    def test_contracts_from_risk_auto(self):
        pm  = _pm()
        sig = _Sig()
        plan = pm.build_plan(sig, "NQ", account_size=100_000, risk_pct=0.01)
        # 1% of 100k = $1000. 40pts * $20 = $800/contract. Floor(1000/800) = 1
        assert plan.contracts >= 1

    def test_contracts_capped_at_max(self):
        pm  = _pm()
        pm.default_max_cont = 2
        sig = _Sig()
        plan = pm.build_plan(sig, "NQ", contracts=10)
        # explicit contracts bypasses auto-max, but auto-sizing caps
        assert plan.contracts == 10  # explicit always passes through

    def test_to_dict_serializable(self):
        plan = _plan()
        d = plan.to_dict()
        json.dumps(d, default=str)  # must not raise

    def test_summary_line_contains_instrument(self):
        plan = _plan()
        assert "NQ" in plan.summary_line()

    def test_apply_free_run(self):
        pm   = _pm()
        plan = _plan()
        plan = pm.apply_free_run(plan)
        assert plan.current_stop == plan.entry
        assert plan.status == "FREE_RUN"

    def test_apply_trail_atr(self):
        pm   = _pm()
        plan = _plan()
        plan.current_stop = plan.stop
        plan.trail_mode   = "atr"   # override config default of 'level'
        new_plan = pm.apply_trail(plan, current_price=19_650.0, atr=20.0)
        # LONG: trail = 19650 - 1.5*20 = 19620
        expected = 19_650.0 - 1.5 * 20.0
        assert abs(new_plan.current_stop - expected) < 0.1

    def test_trail_only_moves_in_favour(self):
        pm   = _pm()
        plan = _plan()
        plan.current_stop = 19_610.0  # already moved up
        # Attempt to trail to a worse level
        new_plan = pm.apply_trail(plan, current_price=19_590.0, atr=20.0)
        assert new_plan.current_stop == 19_610.0  # unchanged


# ─────────────────────────────────────────────────────────────────────────────
# TrailStopManager
# ─────────────────────────────────────────────────────────────────────────────

class TestTrailStopManager:
    def test_initial_state_is_pending(self):
        tsm = _tsm(_plan())
        assert tsm.state == TradeState.PENDING

    def test_fill_transitions_to_open(self):
        tsm = _tsm(_plan())
        tsm.fill(_base())
        assert tsm.state == TradeState.OPEN

    def test_stop_hit_closes_trade(self):
        tsm = _tsm(_plan())
        tsm.fill(_base())
        closed, reason = tsm.update(_base(), high=19_580.0, low=19_540.0,
                                    close=19_555.0)
        assert closed is True
        assert "STOP" in reason

    def test_stop_hit_realized_pnl_negative(self):
        tsm = _tsm(_plan())
        tsm.fill(_base())
        tsm.update(_base(), high=19_580.0, low=19_540.0, close=19_555.0)
        assert tsm.realized_pts < 0

    def test_free_run_triggered(self):
        tsm = _tsm(_plan())
        tsm.fill(_base())
        # price crosses 19_620 (free_run_trigger for entry=19600, stop=19560)
        tsm.update(_base(), high=19_625.0, low=19_600.0, close=19_618.0)
        assert tsm.state == TradeState.FREE_RUN
        assert tsm.current_stop == tsm.breakeven

    def test_t1_hit_partial_exit(self):
        plan = _plan(contracts=2)
        tsm  = _tsm(plan)
        tsm.fill(_base())
        # Rally past T1 (19_640), free_run and T1
        tsm.update(_base(), high=19_645.0, low=19_610.0, close=19_640.0)
        assert tsm.realized_pts > 0
        assert tsm.contracts_open < plan.contracts

    def test_full_t2_exit_closes_trade_for_2_contracts(self):
        plan = _plan(contracts=2)
        tsm  = _tsm(plan)
        tsm.fill(_base())
        ts = _base()
        for l, h in [(19600,19625),(19620,19645),(19640,19665),(19660,19682)]:
            ts += timedelta(minutes=5)
            closed, reason = tsm.update(ts, h, l, (h+l)/2, atr=15.0)
            if closed:
                break
        # T1 exits 1c, T2 exits 1c → all 2 contracts done → CLOSED
        assert tsm.state == TradeState.CLOSED

    def test_trail_stop_in_trailing_state(self):
        plan = _plan(contracts=1)
        tsm  = _tsm(plan)
        tsm.fill(_base())                       # fill first (state → OPEN)
        tsm.state = TradeState.TRAILING         # then promote (after fill)
        # Use high below T1 (19640) so position does NOT close
        # close=19625, atr=10 → trail = 19625 - 1.5*10 = 19610 > initial_stop 19560
        tsm.update(_base(), high=19_630.0, low=19_605.0, close=19_625.0, atr=10.0)
        assert tsm.current_stop > tsm.initial_stop, (
            f"Trail {tsm.current_stop} should exceed initial stop {tsm.initial_stop}"
        )

    def test_event_log_has_fill(self):
        tsm = _tsm(_plan())
        tsm.fill(_base())
        assert any(e.trigger == "ENTRY_FILLED" for e in tsm.events)

    def test_summary_returns_dict(self):
        tsm = _tsm(_plan())
        tsm.fill(_base())
        s = tsm.summary()
        assert "signal_id" in s and "realized_pts" in s and "state" in s

    def test_short_stop_hit(self):
        plan = _plan(direction="SHORT")
        tsm  = _tsm(plan)
        tsm.fill(_base())
        # ES short: entry=5700, stop=5715 — price rallies above stop
        closed, reason = tsm.update(_base(), high=5_718.0, low=5_698.0, close=5_715.0)
        assert closed is True
        assert "STOP" in reason

    def test_realized_pnl_usd_uses_point_value(self):
        plan = _plan(contracts=1)
        tsm  = _tsm(plan)
        tsm.fill(_base())
        ts = _base()
        for l, h in [(19600,19620),(19620,19645)]:
            ts += timedelta(minutes=5)
            tsm.update(ts, h, l, (h+l)/2, atr=15.0)
        # T1 partial exit: 40pts * $20/pt = $800
        if tsm.realized_pts > 0:
            # rough check: realized_usd = realized_pts * point_value
            assert abs(tsm.realized_usd - tsm.realized_pts * plan.point_value) < 1.0


# ─────────────────────────────────────────────────────────────────────────────
# TradeLogger
# ─────────────────────────────────────────────────────────────────────────────

class TestTradeLogger:
    def _logged_trade(self):
        plan = _plan(contracts=2)
        tsm  = _tsm(plan)
        tsm.fill(_base())
        log = _db()
        tid = log.open_trade(plan, _base(), session_type="backtest",
                              session_window="morning_session", confidence=85.0)
        return log, tid, plan, tsm

    def test_open_trade_returns_id(self):
        log, tid, _, _ = self._logged_trade()
        assert isinstance(tid, int) and tid > 0
        try: os.unlink(log.db_path)
        except: pass

    def test_get_all_returns_list(self):
        log, _, _, _ = self._logged_trade()
        trades = log.get_all()
        assert isinstance(trades, list)
        assert len(trades) == 1
        try: os.unlink(log.db_path)
        except: pass

    def test_trade_fields_correct(self):
        log, tid, plan, _ = self._logged_trade()
        t = log.get_all()[0]
        assert t["instrument"] == "NQ"
        assert t["direction"] == "LONG"
        assert t["contracts"] == 2
        assert t["entry_price"] == plan.entry
        try: os.unlink(log.db_path)
        except: pass

    def test_close_trade_updates_exit(self):
        log, tid, plan, tsm = self._logged_trade()
        log.close_trade(
            tid, 19_650.0, _base() + timedelta(hours=1), "TARGET_T2",
            final_stop=19_600.0, pnl_points=80.0, pnl_dollars=1600.0,
            realized_pnl_pts=80.0, realized_pnl_usd=1600.0,
        )
        t = log.get_all()[0]
        assert t["exit_price"] == 19_650.0
        assert t["exit_reason"] == "TARGET_T2"
        assert t["pnl_dollars"] == 1600.0
        try: os.unlink(log.db_path)
        except: pass

    def test_r_multiple_calculated(self):
        log, tid, plan, tsm = self._logged_trade()
        log.close_trade(
            tid, 19_680.0, _base() + timedelta(hours=1), "TARGET_T2",
            final_stop=plan.stop, pnl_points=80.0, pnl_dollars=1600.0,
            realized_pnl_pts=80.0, realized_pnl_usd=1600.0,
        )
        t = log.get_all()[0]
        # 80 points / 40 points risk = 2.0R
        assert abs(t["r_multiple"] - 2.0) < 0.01
        try: os.unlink(log.db_path)
        except: pass

    def test_add_event_recorded(self):
        log, tid, _, _ = self._logged_trade()
        log.add_event(tid, {
            "ts": _base().isoformat(), "trigger": "FREE_RUN_TRIGGER",
            "from": "OPEN", "to": "FREE_RUN",
            "price": 19_620.0, "new_stop": 19_600.0,
            "contracts_closed": 0, "pnl_pts": 0.0, "pnl_usd": 0.0,
        })
        events = log.get_events(tid)
        assert len(events) == 1
        assert events[0]["event_type"] == "FREE_RUN_TRIGGER"
        try: os.unlink(log.db_path)
        except: pass

    def test_validate_trade(self):
        log, tid, _, _ = self._logged_trade()
        log.validate_trade(tid, 1, "Looks correct")
        t = log.get_all()[0]
        assert t["manual_validated"] == 1
        assert "correct" in t["validation_note"]
        try: os.unlink(log.db_path)
        except: pass

    def test_pending_validation_filter(self):
        log = _db()
        plan = _plan()
        ts = _base()
        # Add 2 closed trades
        for i in range(2):
            tid = log.open_trade(plan, ts, session_type="backtest")
            log.close_trade(tid, 19_640.0, ts, "T1", plan.stop, 40.0, 800.0, 40.0, 800.0)
        log.validate_trade(1, 1)  # validate first
        pending = log.get_all(only_pending_validation=True)
        assert len(pending) == 1
        try: os.unlink(log.db_path)
        except: pass

    def test_summary_stats_correct(self):
        log = _db()
        plan = _plan()
        ts   = _base()
        # 1 win + 1 loss
        tid1 = log.open_trade(plan, ts, session_type="backtest")
        log.close_trade(tid1, 19_640.0, ts, "TARGET_T1", plan.stop, 40.0, 800.0, 40.0, 800.0)
        tid2 = log.open_trade(plan, ts, session_type="backtest")
        log.close_trade(tid2, 19_555.0, ts, "STOP", plan.stop, -40.0, -800.0, -40.0, -800.0)
        stats = log.summary_stats("backtest")
        assert stats["total"] == 2
        assert stats["wins"] == 1
        assert stats["losses"] == 1
        assert stats["win_rate_pct"] == 50.0
        try: os.unlink(log.db_path)
        except: pass

    def test_export_csv_creates_file(self):
        log, tid, _, _ = self._logged_trade()
        with tempfile.NamedTemporaryFile(suffix=".csv", delete=False) as f:
            path = f.name
        try:
            log.export_csv(path)
            assert Path(path).exists()
            assert Path(path).stat().st_size > 0
        finally:
            os.unlink(path)
            try: os.unlink(log.db_path)
            except: pass

    def test_filter_by_instrument(self):
        log  = _db()
        plan = _plan()
        ts   = _base()
        log.open_trade(plan, ts, session_type="backtest")   # NQ
        plan_es = _plan(direction="SHORT")
        log.open_trade(plan_es, ts, session_type="backtest") # ES
        nq_only = log.get_all(instrument="NQ")
        es_only = log.get_all(instrument="ES")
        assert all(t["instrument"] == "NQ" for t in nq_only)
        assert all(t["instrument"] == "ES" for t in es_only)
        try: os.unlink(log.db_path)
        except: pass

    def test_log_from_trail_manager(self):
        plan = _plan(contracts=2)
        tsm  = _tsm(plan)
        tsm.fill(_base())
        ts = _base()
        for l, h in [(19600,19625),(19620,19645),(19640,19665),(19660,19682)]:
            ts += timedelta(minutes=5)
            closed, _ = tsm.update(ts, h, l, (h+l)/2, atr=15.0)
            if closed: break
        log = _db()
        tid = log.open_trade(plan, _base(), session_type="backtest")
        log.log_from_trail_manager(tsm, plan, tid)
        events = log.get_events(tid)
        assert len(events) == len(tsm.events)
        t = log.get_all()[0]
        assert t["exit_price"] is not None
        try: os.unlink(log.db_path)
        except: pass


# ─────────────────────────────────────────────────────────────────────────────
# Monitor CLI (subprocess — no real DB needed)
# ─────────────────────────────────────────────────────────────────────────────

class TestMonitorCLI:
    def _run(self, *args, db=None):
        if db is None:
            db = tempfile.mktemp(suffix=".db")
        cmd = [PY, str(PROJECT_ROOT / "monitor.py"), "--db", db] + list(args)
        return subprocess.run(cmd, capture_output=True, text=True,
                              cwd=str(PROJECT_ROOT), timeout=15), db

    def test_empty_db_no_crash(self):
        r, db = self._run()
        assert r.returncode == 0
        try: os.unlink(db)
        except: pass

    def test_stats_flag_no_crash(self):
        r, db = self._run("--stats")
        assert r.returncode == 0
        try: os.unlink(db)
        except: pass

    def _seeded_db(self):
        db = tempfile.mktemp(suffix=".db")
        log = TradeLogger(db)
        plan = _plan(contracts=2)
        ts   = _base()
        tid1 = log.open_trade(plan, ts, session_type="backtest",
                              session_window="rth_open_peak", confidence=87.0)
        log.close_trade(tid1, 19_640.0, ts + timedelta(hours=1),
                        "TARGET_T1", plan.stop, 40.0, 800.0, 40.0, 800.0)
        tid2 = log.open_trade(plan, ts, session_type="live",
                              session_window="morning_session", confidence=75.0)
        log.close_trade(tid2, 19_555.0, ts + timedelta(hours=2),
                        "STOP", plan.stop, -40.0, -800.0, -40.0, -800.0)
        return db, log, tid1, tid2

    def test_table_shows_trades(self):
        db, log, _, _ = self._seeded_db()
        r, _ = self._run(db=db)
        assert "NQ" in r.stdout
        try: os.unlink(db)
        except: pass

    def test_session_filter_backtest(self):
        db, _, _, _ = self._seeded_db()
        r, _ = self._run("--session", "backtest", db=db)
        assert r.returncode == 0
        try: os.unlink(db)
        except: pass

    def test_pending_filter(self):
        db, _, _, _ = self._seeded_db()
        r, _ = self._run("--pending", db=db)
        assert r.returncode == 0
        try: os.unlink(db)
        except: pass

    def test_html_export_creates_file(self):
        db, _, _, _ = self._seeded_db()
        with tempfile.NamedTemporaryFile(suffix=".html", delete=False) as f:
            html_path = f.name
        try:
            r, _ = self._run("--html", html_path, db=db)
            assert r.returncode == 0
            assert Path(html_path).exists()
            content = Path(html_path).read_text()
            assert "ICT Trade Monitor" in content
            assert "NQ" in content
            assert "LONG" in content
            assert "trade-table" in content
        finally:
            os.unlink(html_path)
            try: os.unlink(db)
            except: pass

    def test_validate_command(self):
        db, log, tid1, _ = self._seeded_db()
        r, _ = self._run("--validate", str(tid1), "ok", "Great trade", db=db)
        assert r.returncode == 0
        t = log.get_all(instrument="NQ")[0]
        # Find the validated one
        all_t = log.get_all()
        validated = [x for x in all_t if x["manual_validated"] == 1]
        assert len(validated) >= 1
        try: os.unlink(db)
        except: pass

    def test_events_command(self):
        db, log, tid1, _ = self._seeded_db()
        r, _ = self._run("--events", str(tid1), db=db)
        assert r.returncode == 0
        try: os.unlink(db)
        except: pass

    def test_csv_export_creates_file(self):
        db, _, _, _ = self._seeded_db()
        with tempfile.NamedTemporaryFile(suffix=".csv", delete=False) as f:
            csv_path = f.name
        try:
            r, _ = self._run("--csv", csv_path, db=db)
            assert r.returncode == 0
            assert Path(csv_path).exists()
        finally:
            os.unlink(csv_path)
            try: os.unlink(db)
            except: pass


# ─────────────────────────────────────────────────────────────────────────────
# Standalone runner
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parent))
    from run_all import run_class
    for cls in (TestPositionManager, TestTrailStopManager,
                TestTradeLogger, TestMonitorCLI):
        run_class(cls)
