"""
backtester.py
=============
Two things in one file, by design:

1. `DataFeed` family       → plug in historical CSV, yfinance, or live broker
2. `Backtester`            → run the ICTEngine across historical data and
                             measure performance by time-window & news-day

Everything uses the same Candle objects as ict_engine.py, so the same
signal logic works for backtesting and live trading.
"""

from __future__ import annotations
import csv
import statistics
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import List, Dict, Optional, Iterator
from zoneinfo import ZoneInfo

from ict_engine import Candle, ICTEngine, TradingSignal, VolumeProfile, EconomicCalendar


# =====================================================================
# DATA FEEDS
# =====================================================================

class DataFeed(ABC):
    @abstractmethod
    def load(self) -> List[Candle]:
        pass


class CSVDataFeed(DataFeed):
    """
    CSV with columns: timestamp,open,high,low,close,volume
    timestamps expected in ISO-8601 or YYYY-MM-DD HH:MM:SS
    """

    def __init__(self, path: str, tz: str = "America/New_York"):
        self.path = path
        self.tz = ZoneInfo(tz)

    def load(self) -> List[Candle]:
        candles: List[Candle] = []
        with open(self.path, newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                ts_raw = row["timestamp"]
                ts = datetime.fromisoformat(ts_raw) if "T" in ts_raw \
                    else datetime.strptime(ts_raw, "%Y-%m-%d %H:%M:%S")
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=self.tz)
                candles.append(Candle(
                    timestamp=ts,
                    open=float(row["open"]),
                    high=float(row["high"]),
                    low=float(row["low"]),
                    close=float(row["close"]),
                    volume=int(float(row["volume"]))
                ))
        return candles


class YFinanceFeed(DataFeed):
    """
    Free historical data from yfinance. Good for backtesting.
    Symbols: NQ=F, ES=F, YM=F
    Note: yfinance intraday history is limited (~60 days for 5m).
    """

    def __init__(self, symbol: str, period: str = "60d",
                 interval: str = "5m", tz: str = "America/New_York"):
        self.symbol = symbol
        self.period = period
        self.interval = interval
        self.tz = ZoneInfo(tz)

    def load(self) -> List[Candle]:
        try:
            import yfinance as yf
        except ImportError:
            raise RuntimeError("pip install yfinance")

        df = yf.download(self.symbol, period=self.period,
                         interval=self.interval, progress=False,
                         auto_adjust=False)
        if df.empty:
            return []

        # Flatten multi-index if yfinance returns one
        if hasattr(df.columns, "nlevels") and df.columns.nlevels > 1:
            df.columns = df.columns.get_level_values(0)

        candles: List[Candle] = []
        for ts, row in df.iterrows():
            ts_dt = ts.to_pydatetime()
            if ts_dt.tzinfo is None:
                ts_dt = ts_dt.replace(tzinfo=ZoneInfo("UTC"))
            ts_dt = ts_dt.astimezone(self.tz)
            candles.append(Candle(
                timestamp=ts_dt,
                open=float(row["Open"]),
                high=float(row["High"]),
                low=float(row["Low"]),
                close=float(row["Close"]),
                volume=int(row["Volume"]) if row["Volume"] > 0 else 0
            ))
        return candles


class IBKRFeed(DataFeed):
    """
    Skeleton for Interactive Brokers. Requires:
      pip install ib_insync
      Running TWS or IB Gateway locally
    """

    def __init__(self, symbol: str = "NQ", exchange: str = "CME",
                 duration: str = "30 D", bar_size: str = "5 mins"):
        self.symbol = symbol
        self.exchange = exchange
        self.duration = duration
        self.bar_size = bar_size

    def load(self) -> List[Candle]:
        try:
            from ib_insync import IB, Future
        except ImportError:
            raise RuntimeError("pip install ib_insync")

        ib = IB()
        ib.connect("127.0.0.1", 7497, clientId=1)
        contract = Future(self.symbol, exchange=self.exchange)
        bars = ib.reqHistoricalData(
            contract,
            endDateTime="",
            durationStr=self.duration,
            barSizeSetting=self.bar_size,
            whatToShow="TRADES",
            useRTH=False
        )
        ib.disconnect()
        return [Candle(
            timestamp=b.date if hasattr(b.date, "tzinfo") else b.date,
            open=b.open, high=b.high, low=b.low, close=b.close,
            volume=int(b.volume)
        ) for b in bars]


# =====================================================================
# BACKTESTER
# =====================================================================

@dataclass
class Trade:
    signal_id: str
    instrument: str
    direction: str
    setup_type: str
    entry_time: datetime
    entry: float
    stop: float
    target_1r: float     # 1:1
    target_2r: float     # 2:1
    target_3r: float     # 3:1
    session_window: str
    on_news_day: bool
    # filled-in by the simulator:
    exit_time: Optional[datetime] = None
    exit_price: Optional[float] = None
    exit_reason: Optional[str] = None    # 'stop' | 'target_1r' | 'target_2r' | 'target_3r' | 'timeout'
    r_multiple: Optional[float] = None
    pnl_points: Optional[float] = None


class Backtester:
    """
    Simple, honest backtest:
      - rolling window: walk forward through candles, regenerate signals each bar
      - take the first valid signal per session (avoid signal stuffing)
      - simulate each trade bar-by-bar until stop or 3R target
      - tracks performance by session window and news-day vs normal
    """

    def __init__(self, config: Dict, instrument: str = "NQ"):
        self.config = config
        self.instrument = instrument
        self.spec = config["backtest_settings"]["contract_specifications"][instrument]
        self.params = config["backtest_settings"]["default_parameters"]
        self.volume = VolumeProfile(config)
        self.calendar = EconomicCalendar(config)

    # ---------- trade lifecycle ----------
    def _simulate_trade(self, signal: TradingSignal,
                        future_candles: List[Candle],
                        max_bars: int = 100) -> Trade:
        """Walk through future candles until the trade resolves."""
        r = abs(signal.entry - signal.stop)
        on_news = self.calendar.is_in_blackout(signal.timestamp)[0] or \
                  bool(self.calendar.events_for_day(signal.timestamp.date()))

        if signal.direction == "LONG":
            t1r = signal.entry + r
            t2r = signal.entry + 2 * r
            t3r = signal.entry + 3 * r
        else:
            t1r = signal.entry - r
            t2r = signal.entry - 2 * r
            t3r = signal.entry - 3 * r

        trade = Trade(
            signal_id=signal.signal_id,
            instrument=signal.instrument,
            direction=signal.direction,
            setup_type=signal.setup_type,
            entry_time=signal.timestamp,
            entry=signal.entry,
            stop=signal.stop,
            target_1r=round(t1r, 2),
            target_2r=round(t2r, 2),
            target_3r=round(t3r, 2),
            session_window=signal.session_window,
            on_news_day=on_news
        )

        slippage = self.spec["tick_size"] * self.params["slippage_ticks"]

        for c in future_candles[:max_bars]:
            if signal.direction == "LONG":
                if c.low <= signal.stop:
                    trade.exit_time = c.timestamp
                    trade.exit_price = signal.stop - slippage
                    trade.exit_reason = "stop"
                    trade.r_multiple = -1.0
                    break
                if c.high >= t3r:
                    trade.exit_time = c.timestamp
                    trade.exit_price = t3r - slippage
                    trade.exit_reason = "target_3r"
                    trade.r_multiple = 3.0
                    break
                if c.high >= t2r:
                    # this bar would take out 2R. We keep walking to see if 3R too,
                    # but if the same bar also breaches stop, stop wins (conservative)
                    trade.exit_time = c.timestamp
                    trade.exit_price = t2r - slippage
                    trade.exit_reason = "target_2r"
                    trade.r_multiple = 2.0
                    break
                if c.high >= t1r:
                    trade.exit_time = c.timestamp
                    trade.exit_price = t1r - slippage
                    trade.exit_reason = "target_1r"
                    trade.r_multiple = 1.0
                    break
            else:  # SHORT
                if c.high >= signal.stop:
                    trade.exit_time = c.timestamp
                    trade.exit_price = signal.stop + slippage
                    trade.exit_reason = "stop"
                    trade.r_multiple = -1.0
                    break
                if c.low <= t3r:
                    trade.exit_time = c.timestamp
                    trade.exit_price = t3r + slippage
                    trade.exit_reason = "target_3r"
                    trade.r_multiple = 3.0
                    break
                if c.low <= t2r:
                    trade.exit_time = c.timestamp
                    trade.exit_price = t2r + slippage
                    trade.exit_reason = "target_2r"
                    trade.r_multiple = 2.0
                    break
                if c.low <= t1r:
                    trade.exit_time = c.timestamp
                    trade.exit_price = t1r + slippage
                    trade.exit_reason = "target_1r"
                    trade.r_multiple = 1.0
                    break

        # timeout
        if trade.exit_reason is None:
            last = future_candles[min(max_bars, len(future_candles)) - 1]
            trade.exit_time = last.timestamp
            trade.exit_price = last.close
            trade.exit_reason = "timeout"
            move = (last.close - signal.entry) if signal.direction == "LONG" \
                else (signal.entry - last.close)
            trade.r_multiple = round(move / r, 2) if r > 0 else 0

        trade.pnl_points = round(
            (trade.exit_price - trade.entry) if trade.direction == "LONG"
            else (trade.entry - trade.exit_price), 2)
        return trade

    # ---------- main loop ----------
    def run(self, candles: List[Candle],
            warmup_bars: int = 200,
            bars_per_step: int = 1,
            one_trade_per_session: bool = True) -> List[Trade]:
        engine = ICTEngine(self.config)
        trades: List[Trade] = []
        sessions_with_trade: set = set()

        for i in range(warmup_bars, len(candles) - 1, bars_per_step):
            window_candles = candles[:i + 1]
            engine.load(window_candles)
            signals = engine.find_signals(self.instrument)
            if not signals:
                continue

            top = signals[0]

            if one_trade_per_session:
                session_key = (top.timestamp.date(), top.session_window)
                if session_key in sessions_with_trade:
                    continue

            future = candles[i + 1:]
            trade = self._simulate_trade(top, future)
            trades.append(trade)

            if one_trade_per_session:
                sessions_with_trade.add(
                    (top.timestamp.date(), top.session_window))

        return trades

    # ---------- metrics ----------
    def report(self, trades: List[Trade]) -> Dict:
        if not trades:
            return {"total_trades": 0, "note": "no trades"}

        wins = [t for t in trades if t.r_multiple and t.r_multiple > 0]
        losses = [t for t in trades if t.r_multiple and t.r_multiple < 0]

        total_r = sum(t.r_multiple for t in trades if t.r_multiple is not None)
        win_rate = len(wins) / len(trades) * 100 if trades else 0

        gross_win = sum(t.r_multiple for t in wins) if wins else 0
        gross_loss = abs(sum(t.r_multiple for t in losses)) if losses else 0
        pf = (gross_win / gross_loss) if gross_loss > 0 else float("inf")

        # Equity curve for drawdown/Sharpe
        equity = [0.0]
        for t in trades:
            equity.append(equity[-1] + (t.r_multiple or 0))

        peak = equity[0]
        max_dd = 0.0
        for eq in equity:
            if eq > peak: peak = eq
            dd = peak - eq
            if dd > max_dd: max_dd = dd

        r_series = [t.r_multiple for t in trades if t.r_multiple is not None]
        sharpe = 0.0
        if len(r_series) > 1 and statistics.stdev(r_series) > 0:
            sharpe = statistics.mean(r_series) / statistics.stdev(r_series) \
                     * (252 ** 0.5)

        consecutive = 0
        max_consec_loss = 0
        for t in trades:
            if t.r_multiple and t.r_multiple < 0:
                consecutive += 1
                max_consec_loss = max(max_consec_loss, consecutive)
            else:
                consecutive = 0

        # breakdown: by session window
        by_window: Dict[str, Dict] = {}
        for t in trades:
            w = t.session_window
            by_window.setdefault(w, {"n": 0, "wins": 0, "r_sum": 0.0})
            by_window[w]["n"] += 1
            if t.r_multiple and t.r_multiple > 0:
                by_window[w]["wins"] += 1
            by_window[w]["r_sum"] += t.r_multiple or 0
        for w, s in by_window.items():
            s["win_rate_pct"] = round(s["wins"] / s["n"] * 100, 1)
            s["avg_r"] = round(s["r_sum"] / s["n"], 2)

        # breakdown: news day vs normal
        news_trades = [t for t in trades if t.on_news_day]
        normal_trades = [t for t in trades if not t.on_news_day]

        def _subset_stats(subset: List[Trade]) -> Dict:
            if not subset:
                return {"n": 0}
            w = len([t for t in subset if t.r_multiple and t.r_multiple > 0])
            return {
                "n": len(subset),
                "win_rate_pct": round(w / len(subset) * 100, 1),
                "avg_r": round(sum(t.r_multiple for t in subset
                                   if t.r_multiple is not None) / len(subset), 2)
            }

        # dollar P&L
        point_value = self.spec["point_value"]
        commission = self.params["commission_per_contract"] * 2  # round-trip
        net_points = sum(t.pnl_points for t in trades if t.pnl_points is not None)
        net_dollars = net_points * point_value - (commission * len(trades))

        return {
            "total_trades": len(trades),
            "win_rate_pct": round(win_rate, 1),
            "profit_factor": round(pf, 2) if pf != float("inf") else "inf",
            "total_r": round(total_r, 2),
            "expectancy_per_trade_r": round(total_r / len(trades), 2),
            "max_drawdown_r": round(max_dd, 2),
            "sharpe_annualized": round(sharpe, 2),
            "max_consecutive_losses": max_consec_loss,
            "net_points": round(net_points, 2),
            "net_dollars": round(net_dollars, 2),
            "instrument": self.instrument,
            "point_value_usd": point_value,
            "breakdown_by_window": by_window,
            "breakdown_news_vs_normal": {
                "news_days": _subset_stats(news_trades),
                "normal_days": _subset_stats(normal_trades)
            }
        }
