"""
trade_logger.py
===============
Persistent SQLite trade log for both backtest and live sessions.

Every trade (open, partial, closed) is written in real time.
The monitor tool reads from this same database.

Usage:
    from trade_logger import TradeLogger

    log = TradeLogger("trades.db")
    trade_id = log.open_trade(plan, entry_time=ts)
    log.add_event(trade_id, event)
    log.close_trade(trade_id, exit_price, exit_time, exit_reason, ...)
    trades = log.get_all()
    log.export_csv("trades_export.csv")
"""

from __future__ import annotations

import csv
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Any
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


# ─────────────────────────────────────────────────────────────────────────────
# SCHEMA
# ─────────────────────────────────────────────────────────────────────────────

_DDL = """
CREATE TABLE IF NOT EXISTS trades (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_id           TEXT    NOT NULL,
    session_type        TEXT    NOT NULL DEFAULT 'backtest',  -- 'backtest' | 'live' | 'paper'
    instrument          TEXT    NOT NULL,
    direction           TEXT    NOT NULL,
    setup_type          TEXT,
    entry_time          TEXT,
    exit_time           TEXT,
    entry_price         REAL,
    exit_price          REAL,
    initial_stop        REAL,
    final_stop          REAL,
    breakeven_price     REAL,
    contracts           INTEGER DEFAULT 1,
    point_value         REAL,
    session_window      TEXT,
    confidence          REAL,
    on_news_day         INTEGER DEFAULT 0,

    -- Targets (stored as JSON)
    targets_json        TEXT,

    -- Outcome
    exit_reason         TEXT,       -- STOP, FREE_RUN_STOP, TRAIL_STOP, TARGET_T1..T5, MANUAL
    r_multiple          REAL,
    pnl_points          REAL,
    pnl_dollars         REAL,
    realized_pnl_pts    REAL,       -- actual after partial exits
    realized_pnl_usd    REAL,

    -- MTF context at signal time
    htf_alignment       TEXT,       -- e.g. "3/3" or "2/3"
    htf_bias_1h         TEXT,
    htf_bias_4h         TEXT,
    correlation_snapshot TEXT,       -- JSON of NQ/ES/YM % at signal

    -- Trail stop events (JSON array)
    trail_events_json   TEXT,

    -- Notes
    setup_notes         TEXT,
    manual_validated    INTEGER DEFAULT 0,  -- 0=pending, 1=ok, 2=flagged
    validation_note     TEXT,

    created_at          TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_trades_instrument ON trades(instrument);
CREATE INDEX IF NOT EXISTS idx_trades_session ON trades(session_type);
CREATE INDEX IF NOT EXISTS idx_trades_date ON trades(entry_time);
CREATE INDEX IF NOT EXISTS idx_trades_validated ON trades(manual_validated);

CREATE TABLE IF NOT EXISTS trade_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_id    INTEGER NOT NULL REFERENCES trades(id),
    ts          TEXT    NOT NULL,
    event_type  TEXT    NOT NULL,
    from_state  TEXT,
    to_state    TEXT,
    price       REAL,
    new_stop    REAL,
    contracts   INTEGER DEFAULT 0,
    pnl_pts     REAL    DEFAULT 0,
    pnl_usd     REAL    DEFAULT 0,
    note        TEXT
);

CREATE INDEX IF NOT EXISTS idx_events_trade ON trade_events(trade_id);
"""


# ─────────────────────────────────────────────────────────────────────────────
# TRADE LOGGER
# ─────────────────────────────────────────────────────────────────────────────

class TradeLogger:
    """
    SQLite-backed trade journal.
    Thread-safe for single-process use (WAL mode).
    """

    def __init__(self, db_path: str = "trades.db"):
        self.db_path = str(db_path)
        self._init_db()

    # ── database setup ────────────────────────────────────────────────────────

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(_DDL)

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ── write operations ──────────────────────────────────────────────────────

    def open_trade(
        self,
        plan,                          # PositionPlan
        entry_time: datetime,
        session_type: str = "backtest",
        session_window: str = "",
        confidence: float = 0.0,
        on_news_day: bool = False,
        htf_alignment: str = "",
        htf_bias_1h: str = "",
        htf_bias_4h: str = "",
        correlation: Optional[Dict] = None,
        setup_notes: str = "",
    ) -> int:
        """Insert a new trade row, return its DB id."""
        targets_json = json.dumps([{
            "label": t.label, "price": t.price,
            "contracts_out": t.contracts_out, "pnl_dollars": t.pnl_dollars,
        } for t in plan.targets])

        with self._conn() as conn:
            cursor = conn.execute("""
                INSERT INTO trades (
                    signal_id, session_type, instrument, direction, setup_type,
                    entry_time, entry_price, initial_stop, breakeven_price,
                    contracts, point_value, session_window, confidence, on_news_day,
                    targets_json, htf_alignment, htf_bias_1h, htf_bias_4h,
                    correlation_snapshot, setup_notes, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                plan.signal_id, session_type, plan.instrument, plan.direction,
                getattr(plan, "setup_type", ""),
                entry_time.isoformat(), plan.entry, plan.stop,
                plan.breakeven_price, plan.contracts, plan.point_value,
                session_window, confidence, int(on_news_day),
                targets_json, htf_alignment, htf_bias_1h, htf_bias_4h,
                json.dumps(correlation or {}), setup_notes,
                datetime.now(ET).isoformat(),
            ))
            return cursor.lastrowid

    def add_event(self, trade_id: int, event: Dict) -> None:
        """Append a state-machine event to trade_events."""
        with self._conn() as conn:
            conn.execute("""
                INSERT INTO trade_events
                    (trade_id, ts, event_type, from_state, to_state,
                     price, new_stop, contracts, pnl_pts, pnl_usd, note)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """, (
                trade_id,
                event.get("ts", datetime.now(ET).isoformat()),
                event.get("trigger", event.get("event_type", "")),
                event.get("from", ""),
                event.get("to", ""),
                event.get("price"),
                event.get("new_stop"),
                event.get("contracts_closed", 0),
                event.get("pnl_pts", 0.0),
                event.get("pnl_usd", 0.0),
                event.get("note", ""),
            ))

    def close_trade(
        self,
        trade_id: int,
        exit_price: float,
        exit_time: datetime,
        exit_reason: str,
        final_stop: float,
        pnl_points: float,
        pnl_dollars: float,
        realized_pnl_pts: float,
        realized_pnl_usd: float,
        trail_events: Optional[List[Dict]] = None,
    ) -> None:
        """Update the trade row with exit data."""
        entry_price, risk_pts = self._get_entry_risk(trade_id)
        r_mult = round(pnl_points / risk_pts, 2) if risk_pts else 0.0

        with self._conn() as conn:
            conn.execute("""
                UPDATE trades SET
                    exit_time=?, exit_price=?, final_stop=?, exit_reason=?,
                    r_multiple=?, pnl_points=?, pnl_dollars=?,
                    realized_pnl_pts=?, realized_pnl_usd=?,
                    trail_events_json=?
                WHERE id=?
            """, (
                exit_time.isoformat(), exit_price, final_stop, exit_reason,
                r_mult, pnl_points, pnl_dollars,
                realized_pnl_pts, realized_pnl_usd,
                json.dumps(trail_events or []),
                trade_id,
            ))

    def validate_trade(
        self, trade_id: int, status: int, note: str = ""
    ) -> None:
        """Set manual validation: 0=pending, 1=ok, 2=flagged."""
        with self._conn() as conn:
            conn.execute(
                "UPDATE trades SET manual_validated=?, validation_note=? WHERE id=?",
                (status, note, trade_id)
            )

    # ── read operations ───────────────────────────────────────────────────────

    def _get_entry_risk(self, trade_id: int) -> tuple[float, float]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT entry_price, initial_stop FROM trades WHERE id=?",
                (trade_id,)
            ).fetchone()
        if not row:
            return 0.0, 1.0
        return row["entry_price"], abs(row["entry_price"] - row["initial_stop"])

    def get_all(
        self,
        session_type: Optional[str] = None,
        instrument: Optional[str] = None,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        only_closed: bool = False,
        only_pending_validation: bool = False,
    ) -> List[Dict]:
        """Fetch trades with optional filters. Returns list of dicts."""
        clauses = []
        params  = []
        if session_type:
            clauses.append("session_type=?"); params.append(session_type)
        if instrument:
            clauses.append("instrument=?"); params.append(instrument)
        if from_date:
            clauses.append("entry_time>=?"); params.append(from_date)
        if to_date:
            clauses.append("entry_time<=?"); params.append(to_date + "T23:59:59")
        if only_closed:
            clauses.append("exit_price IS NOT NULL")
        if only_pending_validation:
            clauses.append("manual_validated=0 AND exit_price IS NOT NULL")

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM trades {where} ORDER BY entry_time DESC",
                params
            ).fetchall()
        return [dict(r) for r in rows]

    def get_events(self, trade_id: int) -> List[Dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM trade_events WHERE trade_id=? ORDER BY ts",
                (trade_id,)
            ).fetchall()
        return [dict(r) for r in rows]

    def get_open_trades(self) -> List[Dict]:
        return self.get_all(only_closed=False)

    def summary_stats(
        self, session_type: Optional[str] = None
    ) -> Dict:
        """Quick performance stats for a session type."""
        trades = self.get_all(session_type=session_type, only_closed=True)
        if not trades:
            return {"total": 0}
        rs = [t["r_multiple"] for t in trades if t["r_multiple"] is not None]
        wins = [r for r in rs if r > 0]
        losses = [r for r in rs if r <= 0]
        pnl_usd = [t["pnl_dollars"] for t in trades if t["pnl_dollars"] is not None]
        gross_w = sum(r for r in rs if r > 0)
        gross_l = abs(sum(r for r in rs if r < 0))
        return {
            "total":           len(trades),
            "wins":            len(wins),
            "losses":          len(losses),
            "win_rate_pct":    round(len(wins) / len(rs) * 100, 1) if rs else 0,
            "total_r":         round(sum(rs), 2),
            "avg_r":           round(sum(rs) / len(rs), 3) if rs else 0,
            "profit_factor":   round(gross_w / gross_l, 2) if gross_l else float("inf"),
            "total_pnl_usd":   round(sum(pnl_usd), 2),
            "avg_pnl_usd":     round(sum(pnl_usd) / len(pnl_usd), 2) if pnl_usd else 0,
            "pending_validation": sum(1 for t in trades if t["manual_validated"] == 0),
        }

    # ── export ────────────────────────────────────────────────────────────────

    def export_csv(self, path: str, **filters) -> str:
        trades = self.get_all(**filters)
        if not trades:
            return "No trades to export."
        fieldnames = list(trades[0].keys())
        with open(path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(trades)
        return f"Exported {len(trades)} trades → {path}"

    def export_json(self, path: str, **filters) -> str:
        trades = self.get_all(**filters)
        with open(path, "w") as f:
            json.dump(trades, f, indent=2, default=str)
        return f"Exported {len(trades)} trades → {path}"

    # ── convenience: log a complete TrailStopManager result ──────────────────

    def log_from_trail_manager(
        self,
        tsm,                # TrailStopManager
        plan,               # PositionPlan
        trade_id: int,
    ) -> None:
        """Write all events from a TrailStopManager to the DB."""
        for e in tsm.event_log():
            self.add_event(trade_id, e)

        if tsm.state.value == "CLOSED":
            self.close_trade(
                trade_id=trade_id,
                exit_price=tsm.exit_price or tsm.entry,
                exit_time=tsm.exit_time or datetime.now(ET),
                exit_reason=tsm.exit_reason or "UNKNOWN",
                final_stop=tsm.current_stop,
                pnl_points=tsm.realized_pts,
                pnl_dollars=tsm.realized_usd,
                realized_pnl_pts=tsm.realized_pts,
                realized_pnl_usd=tsm.realized_usd,
                trail_events=tsm.event_log(),
            )
