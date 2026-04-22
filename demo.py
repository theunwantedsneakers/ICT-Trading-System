"""
demo.py
=======
Full end-to-end demonstration of the v3 system using realistic synthetic data.

Runs all 15 registered setups across 600 bars of NQ/ES/YM, produces:
  - Signal log with per-signal HTF alignment and thesis
  - Backtester performance report
  - Breakdown by setup / by window / news-day vs normal
  - AI-ready signal export

Run:  python demo.py
"""

from __future__ import annotations
import json
import random
import statistics
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from ict_engine import Candle, load_config
from mtf_engine import MTFData, MultiTimeframeAnalysis, SetupRunner
from correlation import CorrelationReport
from context import DailyContext
from backtester import Backtester

ET = ZoneInfo("America/New_York")
SEP = "─" * 68


# ─────────────────────────────────────────────────────────────────────
# Realistic synthetic data generator
# ─────────────────────────────────────────────────────────────────────

def make_session_candles(
    start: datetime,
    start_price: float,
    drift_per_bar: float,
    n_days: int,
    noise: float = 4.0,
    big_move_prob: float = 0.05,
    seed: int = 42,
) -> list[Candle]:
    """
    Generate synthetic 5-minute RTH bars (9:30–16:00 ET).
    Each day has its own intraday pattern (open strong, lunch dip, close trend).
    """
    random.seed(seed)
    candles: list[Candle] = []
    price = start_price

    BARS_PER_HOUR = 12
    OPEN_BARS  = range(0, BARS_PER_HOUR)      # 9:30–10:30  strong
    MORNING    = range(12, BARS_PER_HOUR * 2)  # 10:30–12:00
    LUNCH      = range(24, BARS_PER_HOUR * 3)  # 12:00–13:30 flat
    AFTERNOON  = range(36, BARS_PER_HOUR * 5)  # 13:30–15:00
    CLOSING    = range(60, 78)                 # 15:00–16:00 strong

    for day in range(n_days):
        day_offset = day * timedelta(days=1)
        # Skip weekends
        session_date = (start + day_offset).date()
        if session_date.weekday() >= 5:  # Sat/Sun
            continue

        # Day-level drift: mostly with the trend, occasional reversal day
        day_type = random.choices(
            ["trend_up", "trend_down", "reversal", "chop"],
            weights=[0.4, 0.3, 0.15, 0.15]
        )[0]
        day_drift = {
            "trend_up":   abs(drift_per_bar) * 1.5,
            "trend_down": -abs(drift_per_bar) * 1.2,
            "reversal":   -drift_per_bar * 0.5,
            "chop":        0.0,
        }[day_type]

        day_price = price
        for bar in range(78):   # 78 five-min bars in RTH
            ts = start + day_offset + timedelta(minutes=5 * bar)
            ts = ts.replace(tzinfo=ET)

            # Intraday shape
            if bar in OPEN_BARS:
                bar_drift = day_drift * 1.5  # open amplified
            elif bar in LUNCH:
                bar_drift = day_drift * 0.1  # lunch quiet
            elif bar in CLOSING:
                bar_drift = day_drift * 1.3  # close push
            else:
                bar_drift = day_drift

            move = bar_drift + random.gauss(0, noise)
            if random.random() < big_move_prob:
                move *= random.uniform(3.5, 5.0)

            # Occasional FVG-creating gaps
            if random.random() < 0.04:
                day_price += random.choice([-1, 1]) * noise * 1.8

            o = day_price
            c = o + move
            h = max(o, c) + abs(random.gauss(0, noise * 0.4))
            l = min(o, c) - abs(random.gauss(0, noise * 0.4))

            vol = (
                random.randint(8_000, 15_000) if bar in OPEN_BARS else
                random.randint(3_000,  6_000) if bar in LUNCH else
                random.randint(7_000, 13_000) if bar in CLOSING else
                random.randint(4_000,  8_000)
            )

            candles.append(Candle(ts, round(o, 2), round(h, 2),
                                  round(l, 2), round(c, 2), vol))
            day_price = c

        price = day_price  # carry price into next day

    return candles


# ─────────────────────────────────────────────────────────────────────
# Walk-forward signal scanner
# ─────────────────────────────────────────────────────────────────────

def walk_forward_scan(
    nq_all, es_all, ym_all,
    config, ctx,
    warmup: int = 200,
    step: int = 3,
) -> list[dict]:
    """Walk forward through bars, running all setups at each step."""
    runner = SetupRunner(config, ctx)
    all_signals = []
    sessions_seen: set = set()

    for i in range(warmup, len(nq_all) - 1, step):
        sub_nq = nq_all[:i + 1]
        sub_es = es_all[:i + 1]
        sub_ym = ym_all[:i + 1]

        mtf_nq = MTFData.from_5m("NQ", sub_nq)
        mtf_es = MTFData.from_5m("ES", sub_es)
        mtf_ym = MTFData.from_5m("YM", sub_ym)
        mtf_by = {"NQ": mtf_nq, "ES": mtf_es, "YM": mtf_ym}
        corr = CorrelationReport(mtf_by)

        for inst in ["NQ", "ES", "YM"]:
            signals = runner.run(mtf_by, inst, corr)
            for sig in signals:
                key = (sig.timestamp.date(),
                       sig.session_window,
                       sig.setup_type,
                       inst)
                if key in sessions_seen:
                    continue
                sessions_seen.add(key)
                all_signals.append({
                    "signal": sig,
                    "future_candles": {
                        "NQ": nq_all[i + 1:],
                        "ES": es_all[i + 1:],
                        "YM": ym_all[i + 1:],
                    }[inst],
                    "corr_snapshot": corr.to_dict(),
                })

    return all_signals


# ─────────────────────────────────────────────────────────────────────
# Mini backtester (R-multiple simulation)
# ─────────────────────────────────────────────────────────────────────

def simulate_trade(sig, future_candles, slippage_ticks=1, tick_size=0.25) -> dict:
    entry     = sig.entry
    stop      = sig.stop
    direction = sig.direction
    r         = abs(entry - stop)
    if r < 0.01:
        return None
    slip = tick_size * slippage_ticks

    t1r = entry + (r if direction == "LONG" else -r)
    t2r = entry + (2 * r if direction == "LONG" else -2 * r)
    t3r = entry + (3 * r if direction == "LONG" else -3 * r)

    for c in future_candles[:120]:
        if direction == "LONG":
            if c.low <= stop:
                return {"result": "STOP", "r": -1.0,
                        "pnl": stop - entry - slip}
            if c.high >= t3r:
                return {"result": "T3", "r": 3.0,
                        "pnl": t3r - entry - slip}
            if c.high >= t2r:
                return {"result": "T2", "r": 2.0,
                        "pnl": t2r - entry - slip}
            if c.high >= t1r:
                return {"result": "T1", "r": 1.0,
                        "pnl": t1r - entry - slip}
        else:
            if c.high >= stop:
                return {"result": "STOP", "r": -1.0,
                        "pnl": entry - stop - slip}
            if c.low <= t3r:
                return {"result": "T3", "r": 3.0,
                        "pnl": entry - t3r - slip}
            if c.low <= t2r:
                return {"result": "T2", "r": 2.0,
                        "pnl": entry - t2r - slip}
            if c.low <= t1r:
                return {"result": "T1", "r": 1.0,
                        "pnl": entry - t1r - slip}

    last = future_candles[-1].close if future_candles else entry
    move = (last - entry) if direction == "LONG" else (entry - last)
    return {"result": "TIMEOUT", "r": round(move / r, 2),
            "pnl": move - slip}


def performance_report(results: list[dict]) -> dict:
    if not results:
        return {"total": 0}
    rs = [t["r"] for t in results if t.get("r") is not None]
    wins  = [r for r in rs if r > 0]
    total = len(rs)
    win_r = len(wins) / total * 100 if total else 0
    total_r = sum(rs)
    gross_win  = sum(r for r in wins)
    gross_loss = abs(sum(r for r in rs if r < 0))
    pf = (gross_win / gross_loss) if gross_loss else float("inf")

    # max drawdown
    equity, peak, mdd = [0.0], 0.0, 0.0
    for r in rs:
        equity.append(equity[-1] + r)
        peak = max(peak, equity[-1])
        mdd  = max(mdd, peak - equity[-1])

    return {
        "total_trades":     total,
        "win_rate_pct":     round(win_r, 1),
        "profit_factor":    round(pf, 2) if pf != float("inf") else "inf",
        "total_r":          round(total_r, 2),
        "expectancy_r":     round(total_r / total, 3) if total else 0,
        "max_drawdown_r":   round(mdd, 2),
        "wins":             len(wins),
        "losses":           total - len(wins),
        "exit_breakdown":   {
            k: sum(1 for t in results if t.get("result") == k)
            for k in ("T1", "T2", "T3", "STOP", "TIMEOUT")
        },
    }


def breakdown_by(results, key_fn, label):
    groups: dict[str, list] = {}
    for t in results:
        k = key_fn(t)
        groups.setdefault(k, []).append(t)
    out = {}
    for k, g in sorted(groups.items()):
        rs = [t["r"] for t in g if t.get("r") is not None]
        w  = sum(1 for r in rs if r > 0)
        out[k] = {
            "n":         len(rs),
            "win_pct":   round(w / len(rs) * 100, 1) if rs else 0,
            "total_r":   round(sum(rs), 2),
            "avg_r":     round(sum(rs) / len(rs), 3) if rs else 0,
        }
    return out


# ─────────────────────────────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────────────────────────────

def main():
    print(f"\n{SEP}")
    print(f"  ICT v3  —  END-TO-END DEMO  (synthetic data, all 15 setups)")
    print(f"  {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print(f"{SEP}")

    config = load_config("ict_config_v2.json")
    ctx    = DailyContext.load("daily_context.json")

    # ── Registered setups ────────────────────────────────────────────
    from setups import discover_setups
    all_setups = discover_setups()
    print(f"\n  Registered setups: {len(all_setups)}")
    for cls in all_setups:
        s = cls()
        print(f"    ▸ {s.name:<44} {s.direction:<6} {s.timeframe}/{s.htf_required}")

    # ── Generate synthetic data ──────────────────────────────────────
    print(f"\n{SEP}")
    print(f"  GENERATING SYNTHETIC DATA  (30 trading days, 3 instruments)")
    print(f"{SEP}")
    base = datetime(2026, 3, 9, 9, 30)
    nq_all = make_session_candles(base, 19_500, 1.8, 45, noise=5.0, seed=11)
    es_all = make_session_candles(base,  5_800, 0.5, 45, noise=1.5, seed=22)
    ym_all = make_session_candles(base, 38_000, 3.5, 45, noise=10,  seed=33)

    print(f"  NQ: {len(nq_all)} bars  "
          f"{nq_all[0].timestamp.date()} → {nq_all[-1].timestamp.date()}")
    print(f"  ES: {len(es_all)} bars  "
          f"price range {min(c.low for c in es_all):.0f}–"
          f"{max(c.high for c in es_all):.0f}")
    print(f"  YM: {len(ym_all)} bars")

    # ── Walk-forward scan ────────────────────────────────────────────
    print(f"\n{SEP}")
    print(f"  WALK-FORWARD SCAN  (step=3 bars)")
    print(f"{SEP}")
    signal_dicts = walk_forward_scan(
        nq_all, es_all, ym_all, config, ctx,
        warmup=200, step=3,
    )
    print(f"  Signals found: {len(signal_dicts)}")

    # ── Simulate each trade ──────────────────────────────────────────
    results = []
    for sd in signal_dicts:
        sig = sd["signal"]
        outcome = simulate_trade(sig, sd["future_candles"])
        if outcome:
            results.append({
                "setup":    sig.setup_type,
                "inst":     sig.instrument,
                "dir":      sig.direction,
                "window":   sig.session_window or "unknown",
                "conf":     sig.confidence,
                **outcome,
            })

    # ── Print a sample of signals ────────────────────────────────────
    print(f"\n{SEP}")
    print(f"  SAMPLE SIGNALS  (first 5)")
    print(f"{SEP}")
    for sd in signal_dicts[:5]:
        sig = sd["signal"]
        corr = sd["corr_snapshot"]
        print(f"\n  ┌─ {sig.setup_type}")
        print(f"  │  {sig.instrument}  {sig.direction}  conf={sig.confidence}  "
              f"@ {sig.timestamp.strftime('%m-%d %H:%M')}")
        print(f"  │  entry={sig.entry}  stop={sig.stop}  "
              f"risk={sig.risk_points}pts")
        print(f"  │  T1={sig.targets[0]['level']}  "
              f"T2={sig.targets[1]['level']}  T3={sig.targets[2]['level']}")
        for n in sig.notes:
            if n and not n.startswith("htf_breakdown"):
                print(f"  │  ↳ {n[:90]}")
        nq_ch = corr.get("pct_change", {}).get("NQ", 0)
        es_ch = corr.get("pct_change", {}).get("ES", 0)
        ym_ch = corr.get("pct_change", {}).get("YM", 0)
        print(f"  │  NQ {nq_ch:+.2f}%  ES {es_ch:+.2f}%  YM {ym_ch:+.2f}%  "
              f"leader={corr.get('leader')}")
        print(f"  └─ window: {sig.session_window}")

    # ── Overall performance ──────────────────────────────────────────
    print(f"\n{SEP}")
    print(f"  PERFORMANCE REPORT  ({len(results)} trades simulated)")
    print(f"{SEP}")
    overall = performance_report(results)
    for k, v in overall.items():
        if k == "exit_breakdown":
            print(f"    {'exit_breakdown':<22}  {v}")
        else:
            print(f"    {k:<22}  {v}")

    # ── Breakdown by setup ───────────────────────────────────────────
    print(f"\n  BY SETUP:")
    print(f"  {'Setup':<46} {'N':>4} {'Win%':>6} {'TotalR':>8} {'AvgR':>7}")
    print(f"  {'─'*46} {'─'*4} {'─'*6} {'─'*8} {'─'*7}")
    by_setup = breakdown_by(results, lambda t: t["setup"], "setup")
    for name, s in sorted(by_setup.items(), key=lambda x: -x[1]["avg_r"]):
        print(f"  {name:<46} {s['n']:>4} {s['win_pct']:>5.1f}% "
              f"{s['total_r']:>8.2f} {s['avg_r']:>7.3f}")

    # ── Breakdown by window ──────────────────────────────────────────
    print(f"\n  BY SESSION WINDOW:")
    print(f"  {'Window':<28} {'N':>4} {'Win%':>6} {'TotalR':>8} {'AvgR':>7}")
    print(f"  {'─'*28} {'─'*4} {'─'*6} {'─'*8} {'─'*7}")
    by_window = breakdown_by(results, lambda t: t["window"], "window")
    for name, s in sorted(by_window.items(), key=lambda x: -x[1]["avg_r"]):
        print(f"  {name:<28} {s['n']:>4} {s['win_pct']:>5.1f}% "
              f"{s['total_r']:>8.2f} {s['avg_r']:>7.3f}")

    # ── Breakdown by instrument ──────────────────────────────────────
    print(f"\n  BY INSTRUMENT:")
    print(f"  {'Instrument':<12} {'N':>4} {'Win%':>6} {'TotalR':>8} {'AvgR':>7}")
    print(f"  {'─'*12} {'─'*4} {'─'*6} {'─'*8} {'─'*7}")
    by_inst = breakdown_by(results, lambda t: t["inst"], "instrument")
    for name, s in sorted(by_inst.items(), key=lambda x: -x[1]["avg_r"]):
        print(f"  {name:<12} {s['n']:>4} {s['win_pct']:>5.1f}% "
              f"{s['total_r']:>8.2f} {s['avg_r']:>7.3f}")

    # ── Breakdown by confidence tier ─────────────────────────────────
    def conf_tier(t):
        c = t.get("conf", 0)
        if c >= 90: return "90-100 (elite)"
        if c >= 80: return "80-89  (high)"
        if c >= 70: return "70-79  (good)"
        return               "60-69  (ok)"

    print(f"\n  BY CONFIDENCE TIER:")
    print(f"  {'Tier':<22} {'N':>4} {'Win%':>6} {'TotalR':>8} {'AvgR':>7}")
    print(f"  {'─'*22} {'─'*4} {'─'*6} {'─'*8} {'─'*7}")
    by_conf = breakdown_by(results, conf_tier, "confidence")
    for name, s in sorted(by_conf.items()):
        print(f"  {name:<22} {s['n']:>4} {s['win_pct']:>5.1f}% "
              f"{s['total_r']:>8.2f} {s['avg_r']:>7.3f}")

    # ── Save full signal log for AI review ───────────────────────────
    log_path = "signal_log_demo.json"
    log = []
    for sd, res in zip(signal_dicts, results):
        sig = sd["signal"]
        entry = sig.to_dict()
        entry["outcome"] = res
        log.append(entry)
    with open(log_path, "w") as f:
        json.dump(log, f, indent=2, default=str)
    print(f"\n  Full signal log saved → {log_path}")
    print(f"  (Use with: python main.py ai {log_path} claude)")

    print(f"\n{SEP}")
    print(f"  DEMO COMPLETE")
    print(f"  Next: run 'python main.py daily' each morning")
    print(f"         run 'python main.py setups'  to see all {len(all_setups)} setups")
    print(f"         copy setups/_template.py to add your own idea")
    print(f"{SEP}\n")


if __name__ == "__main__":
    main()
