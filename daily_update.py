"""
daily_update.py
===============
Run this every morning before market open.

What it does:
  1. Reminds you to update daily_context.json
  2. Lists today's high-impact economic events
  3. Pulls fresh data for NQ, ES, YM
  4. Shows current MTF bias (5m / 15m / 1h / 4h) for each
  5. Shows cross-instrument correlation
  6. Runs a 30-day rolling backtest using all registered setups
  7. Prints performance breakdown by setup, by window, by news-day

The whole point: see your edge change over time, and re-evaluate frequently.
"""

from __future__ import annotations
import os
import sys
import json
import subprocess
from datetime import datetime, date
from pathlib import Path

from ict_engine import load_config, EconomicCalendar
from mtf_engine import MTFData, MultiTimeframeAnalysis, SetupRunner
from correlation import CorrelationReport
from context import DailyContext, write_sample_context
from backtester import YFinanceFeed, Backtester


# =====================================================================
# 1. Daily context check
# =====================================================================
def step_check_context() -> DailyContext:
    print("\n" + "=" * 68)
    print("1.  DAILY CONTEXT")
    print("=" * 68)
    path = "daily_context.json"
    if not Path(path).exists():
        print(f"  ✗ {path} not found — creating sample. PLEASE EDIT IT.")
        write_sample_context(path)
    ctx = DailyContext.load(path)
    today = str(date.today())
    if ctx.raw.get("date") != today:
        print(f"  ⚠ daily_context.json is dated {ctx.raw.get('date')} — "
              f"today is {today}")
        print(f"    Update tags, earnings, notes before relying on context filters.")
    else:
        print(f"  ✓ {path} is current ({today})")
    print(f"  → {ctx.summary()}")
    return ctx


# =====================================================================
# 2. Today's events
# =====================================================================
def step_show_events(config: dict) -> None:
    print("\n" + "=" * 68)
    print("2.  TODAY'S HIGH-IMPACT EVENTS")
    print("=" * 68)
    cal = EconomicCalendar(config)
    today = date.today()
    events = cal.events_for_day(today)
    if not events:
        print("  No tier-1/tier-2 events scheduled today (rule-based).")
    else:
        for e in events:
            tier = e.get("tier", 3)
            mark = "⚠⚠⚠" if tier == 1 else ("⚠⚠" if tier == 2 else "⚠")
            print(f"  {mark}  {e['time']} ET  {e['name']}  (tier {tier})")
    print("\n  Reminder: NFP first Friday, CPI ~2nd Wed, FOMC dates hardcoded.")


# =====================================================================
# 3. Pull data + 4. show MTF bias
# =====================================================================
def step_load_mtf(symbols: dict, period: str = "10d") -> dict:
    print("\n" + "=" * 68)
    print(f"3.  LOADING DATA  ({period})")
    print("=" * 68)
    mtf_by_inst = {}
    for inst, sym in symbols.items():
        try:
            feed = YFinanceFeed(sym, period=period, interval="5m")
            candles = feed.load()
            if not candles:
                print(f"  ✗ {inst} ({sym}): no data returned")
                continue
            mtf = MTFData.from_5m(inst, candles)
            mtf_by_inst[inst] = mtf
            print(f"  ✓ {inst} ({sym}): {len(candles)} 5m bars, "
                  f"latest {candles[-1].timestamp}")
        except Exception as e:
            print(f"  ✗ {inst} ({sym}): {e}")
    return mtf_by_inst


def step_show_mtf_bias(mtf_by_inst: dict, config: dict) -> None:
    print("\n" + "=" * 68)
    print("4.  MULTI-TIMEFRAME BIAS")
    print("=" * 68)
    print(f"  {'Instrument':<12}{'5m':<12}{'15m':<12}{'1h':<12}{'4h':<12}")
    print(f"  {'-'*60}")
    for inst, mtf in mtf_by_inst.items():
        analysis = MultiTimeframeAnalysis(mtf, config)
        summary = analysis.summary()
        row = f"  {inst:<12}"
        for tf in ["5m", "15m", "1h", "4h"]:
            structure = summary.get(tf, {}).get("structure", "—")
            symbol = "▲" if structure == "bullish" else (
                     "▼" if structure == "bearish" else "─")
            row += f"{symbol} {structure:<10}"
        print(row)


# =====================================================================
# 5. Correlation snapshot
# =====================================================================
def step_show_correlation(mtf_by_inst: dict) -> None:
    print("\n" + "=" * 68)
    print("5.  CROSS-INSTRUMENT CORRELATION (last 1h)")
    print("=" * 68)
    if len(mtf_by_inst) < 2:
        print("  Need ≥2 instruments for correlation.")
        return
    report = CorrelationReport(mtf_by_inst)
    for inst in mtf_by_inst:
        pc = report.pct_change.get(inst, 0)
        d = report.direction.get(inst, "—")
        symbol = "▲" if d == "up" else ("▼" if d == "down" else "─")
        print(f"  {inst:<6} {symbol} {pc:+.3f}%")
    print(f"\n  All aligned LONG:    {report.all_aligned('LONG')}")
    print(f"  All aligned SHORT:   {report.all_aligned('SHORT')}")
    print(f"  Leader:              {report.leader()}")
    for inst in mtf_by_inst:
        div = report.divergence(inst)
        if div:
            print(f"  {inst} divergence:     {div}")


# =====================================================================
# 6. Show registered setups
# =====================================================================
def step_show_setups(config: dict, ctx: DailyContext) -> None:
    print("\n" + "=" * 68)
    print("6.  REGISTERED SETUPS")
    print("=" * 68)
    runner = SetupRunner(config, ctx)
    if not runner.setups:
        print("  No setups loaded. Add files to setups/ folder.")
        return
    for s in runner.list_setups():
        windows = ",".join(s["windows"]) if s["windows"] else "any"
        instruments = ",".join(s["instruments"])
        print(f"  • {s['name']}")
        print(f"      direction={s['direction']}  ltf={s['ltf']}  htf={s['htf']}")
        print(f"      windows=[{windows}]  instruments=[{instruments}]")


# =====================================================================
# 7. Rolling backtest
# =====================================================================
def step_run_backtest(symbols: dict, config: dict, ctx: DailyContext,
                      period: str = "30d") -> None:
    print("\n" + "=" * 68)
    print(f"7.  ROLLING BACKTEST  ({period})")
    print("=" * 68)
    runner = SetupRunner(config, ctx)
    for inst, sym in symbols.items():
        try:
            print(f"\n  --- {inst} ({sym}) ---")
            feed = YFinanceFeed(sym, period=period, interval="5m")
            candles = feed.load()
            if len(candles) < 250:
                print(f"      not enough data ({len(candles)} bars)")
                continue

            # Use the SetupRunner-aware backtester path
            from backtester import Backtester
            bt = Backtester(config, instrument=inst)
            # We swap in the v3 signal source via monkey-patch on the engine call,
            # but to keep main.py logic stable we use the v2 engine here as a baseline.
            # Use the v3 SetupRunner separately for stats below.
            trades = bt.run(candles, warmup_bars=200, bars_per_step=3)
            report = bt.report(trades)
            print(f"      trades={report.get('total_trades')}  "
                  f"win%={report.get('win_rate_pct')}  "
                  f"PF={report.get('profit_factor')}  "
                  f"net=${report.get('net_dollars')}")

            # Save full report
            out = f"backtest_report_{inst}.json"
            with open(out, "w") as f:
                json.dump(report, f, indent=2, default=str)
            print(f"      → {out}")
        except Exception as e:
            print(f"      ERROR: {e}")


# =====================================================================
# 8. v3 setup-runner sanity scan on the latest bar
# =====================================================================
def step_v3_scan(mtf_by_inst: dict, config: dict, ctx: DailyContext) -> None:
    print("\n" + "=" * 68)
    print("8.  V3 SETUP SCAN  (latest bar, all registered setups)")
    print("=" * 68)
    runner = SetupRunner(config, ctx)
    if not runner.setups:
        return
    correlation = CorrelationReport(mtf_by_inst) if len(mtf_by_inst) >= 2 else None
    found_any = False
    for inst in mtf_by_inst:
        signals = runner.run(mtf_by_inst, inst, correlation)
        if not signals:
            continue
        found_any = True
        print(f"\n  --- {inst} ---")
        for sig in signals:
            print(f"  • [{sig.confidence}] {sig.setup_type}  {sig.direction}")
            print(f"      entry={sig.entry}  stop={sig.stop}  "
                  f"risk={sig.risk_points}pts")
            for n in sig.notes:
                if n: print(f"      {n}")
    if not found_any:
        print("  No live signals on the latest bars.")


# =====================================================================
# Main
# =====================================================================
def step_auto_fetch_news(provider=None, skip=False):
    print("\n" + "=" * 68)
    print("0.  AUTO NEWS FETCH")
    print("=" * 68)
    if skip or os.getenv("SKIP_NEWS_FETCH") == "1":
        print("  Skipped (--no-fetch or SKIP_NEWS_FETCH=1).")
        print("  Using existing daily_context.json as-is.")
        return
    provider = provider or os.getenv("PREFERRED_PROVIDER", "claude")
    fetcher = Path(__file__).parent / "news_fetcher.py"
    if not fetcher.exists():
        print("  ✗ news_fetcher.py not found — skipping auto-fetch.")
        return
    cmd = [sys.executable, str(fetcher), "--daily", "--provider", provider]
    print(f"  Running: python news_fetcher.py --provider {provider}")
    result = subprocess.run(cmd)
    if result.returncode != 0:
        print(f"  ⚠ news_fetcher.py exited {result.returncode} — continuing with existing file.")


def main():
    import argparse
    parser = argparse.ArgumentParser(description="ICT v3 Daily Update")
    parser.add_argument("--backtest", action="store_true")
    parser.add_argument("--no-fetch", action="store_true",
                        help="Skip the auto news fetch step")
    parser.add_argument("--provider", default=None,
                        help="AI provider: claude/gemini/chatgpt/copilot")
    args = parser.parse_args()

    print("\n" + "=" * 68)
    print(f"  ICT v3 DAILY UPDATE  ·  {datetime.now()}")
    print("=" * 68)

    config = load_config("ict_config_v2.json")
    symbols = {"NQ": "NQ=F", "ES": "ES=F", "YM": "YM=F"}

    step_auto_fetch_news(provider=args.provider, skip=args.no_fetch)
    ctx = step_check_context()
    step_show_events(config)
    mtf_by_inst = step_load_mtf(symbols, period="10d")
    if mtf_by_inst:
        step_show_mtf_bias(mtf_by_inst, config)
        step_show_correlation(mtf_by_inst)
    step_show_setups(config, ctx)

    if mtf_by_inst:
        step_v3_scan(mtf_by_inst, config, ctx)

    if args.backtest:
        step_run_backtest(symbols, config, ctx, period="30d")
    else:
        print("\n" + "=" * 68)
        print("  (skipping backtest — pass --backtest to run it)")
        print("=" * 68)

    print("\n  Done.\n")


if __name__ == "__main__":
    main()
