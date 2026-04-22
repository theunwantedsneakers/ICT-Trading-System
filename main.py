"""
main.py  (v3)
=============
Six modes:

    python main.py live [symbol] [interval] [instrument]
        → v2-style single-TF scan with auto-saved signal JSON

    python main.py mtf-live [instrument]
        → v3 multi-timeframe + correlation scan across NQ/ES/YM

    python main.py backtest [symbol] [interval] [instrument] [period]
        → walk-forward backtest with full performance breakdown

    python main.py ai <signal_file.json> [provider|consensus]
        → validate a signal with claude/gemini/chatgpt/copilot

    python main.py setups
        → list every registered plugin setup with its metadata

    python main.py daily [--backtest]
        → run the full daily update workflow
"""

from __future__ import annotations
import sys
import json
from datetime import datetime

from ict_engine import ICTEngine, load_config, TradingSignal
from backtester import Backtester, CSVDataFeed, YFinanceFeed


# =====================================================================
# v2 modes (kept for backward compatibility)
# =====================================================================

def mode_live(config_path: str = "ict_config_v2.json",
              symbol: str = "NQ=F",
              interval: str = "5m",
              instrument: str = "NQ") -> None:
    print(f"\n{'='*68}\nLIVE SCAN  —  {symbol}  interval={interval}\n{'='*68}")
    config = load_config(config_path)

    feed = YFinanceFeed(symbol, period="5d", interval=interval)
    candles = feed.load()
    if not candles:
        print("No data returned.")
        return

    print(f"Loaded {len(candles)} candles, latest {candles[-1].timestamp}")

    engine = ICTEngine(config)
    engine.load(candles)
    signals = engine.find_signals(instrument)

    if not signals:
        last = candles[-1]
        window = engine.volume.get_window(last.timestamp)
        blackout, event = engine.calendar.is_in_blackout(last.timestamp)
        rel_vol = engine.volume.relative_volume(candles, len(candles) - 1)
        print(f"\nNo valid signals on the latest bar.")
        print(f"  Window: {window.get('name')} (trade_allowed={window.get('trade_allowed')})")
        print(f"  News blackout: {blackout} ({event})")
        print(f"  Relative volume: {rel_vol:.2f}x average")
        print(f"  Market structure: {engine.market_structure()}")
        return

    for sig in signals:
        _print_signal(sig)


def mode_backtest(config_path: str = "ict_config_v2.json",
                  symbol: str = "NQ=F",
                  interval: str = "5m",
                  instrument: str = "NQ",
                  period: str = "30d") -> None:
    print(f"\n{'='*68}\nBACKTEST  —  {instrument}  period={period}  "
          f"interval={interval}\n{'='*68}")
    config = load_config(config_path)
    feed = YFinanceFeed(symbol, period=period, interval=interval)
    candles = feed.load()
    if len(candles) < 250:
        print(f"Not enough candles ({len(candles)}). Need 250+.")
        return

    print(f"Loaded {len(candles)} candles, "
          f"{candles[0].timestamp.date()} → {candles[-1].timestamp.date()}")

    bt = Backtester(config, instrument=instrument)
    trades = bt.run(candles, warmup_bars=200, bars_per_step=3)
    report = bt.report(trades)
    print("\nBACKTEST REPORT")
    print(json.dumps(report, indent=2, default=str))


def mode_ai(signal_json_path: str, provider: str = "claude",
            consensus: bool = False) -> None:
    print(f"\n{'='*68}\nAI VALIDATION  —  provider={provider}"
          f"{' + consensus' if consensus else ''}\n{'='*68}")

    with open(signal_json_path, "r") as f:
        signal = json.load(f)

    try:
        from ai_providers import get_provider, ConsensusAnalyzer
    except ImportError as e:
        print(f"AI providers module issue: {e}")
        return

    if consensus:
        analyzer = ConsensusAnalyzer(["claude", "gemini", "chatgpt"])
        print(json.dumps(analyzer.analyze(signal), indent=2))
    else:
        verdict = get_provider(provider).analyze(signal)
        print(json.dumps(verdict.to_dict(), indent=2))


# =====================================================================
# v3 modes
# =====================================================================

def mode_mtf_live(instrument: str = "NQ") -> None:
    print(f"\n{'='*68}\nMTF LIVE SCAN  —  {instrument}\n{'='*68}")
    from mtf_engine import MTFData, MultiTimeframeAnalysis, SetupRunner
    from correlation import CorrelationReport
    from context import DailyContext

    config = load_config("ict_config_v2.json")
    ctx = DailyContext.load("daily_context.json")

    symbols = {"NQ": "NQ=F", "ES": "ES=F", "YM": "YM=F"}
    mtf_by_inst = {}
    for inst, sym in symbols.items():
        try:
            feed = YFinanceFeed(sym, period="10d", interval="5m")
            candles = feed.load()
            if candles:
                mtf_by_inst[inst] = MTFData.from_5m(inst, candles)
                print(f"  ✓ {inst}: {len(candles)} 5m bars")
            else:
                print(f"  ✗ {inst}: no data")
        except Exception as e:
            print(f"  ✗ {inst}: {e}")

    if instrument not in mtf_by_inst:
        print(f"\nNo data for {instrument}, aborting.")
        return

    print(f"\nMulti-TF bias for {instrument}:")
    analysis = MultiTimeframeAnalysis(mtf_by_inst[instrument], config)
    for tf, info in analysis.summary().items():
        print(f"  {tf:<6} {info['structure']:<10} "
              f"OBs={info['order_blocks']:<3} FVGs={info['fvgs']}")

    if len(mtf_by_inst) >= 2:
        corr = CorrelationReport(mtf_by_inst)
        print(f"\nCorrelation snapshot (last 1h):")
        for inst, pc in corr.pct_change.items():
            print(f"  {inst}: {pc:+.3f}%")
        print(f"  Leader: {corr.leader()}")

    print(f"\nRunning all registered setups...")
    runner = SetupRunner(config, ctx)
    correlation = CorrelationReport(mtf_by_inst) if len(mtf_by_inst) >= 2 else None
    signals = runner.run(mtf_by_inst, instrument, correlation)

    if not signals:
        print("  No signals on the latest bar.")
        return
    for sig in signals:
        _print_signal(sig)


def mode_setups() -> None:
    print(f"\n{'='*68}\nREGISTERED SETUPS\n{'='*68}")
    from setups import discover_setups
    setups = discover_setups()
    if not setups:
        print("  No setups found in setups/ folder.")
        return
    for cls in setups:
        s = cls()
        print(f"\n  ▶ {s.name}")
        print(f"      class:        {cls.__name__}")
        print(f"      direction:    {s.direction}")
        print(f"      timeframes:   ltf={s.timeframe} htf={s.htf_required}")
        print(f"      instruments:  {s.metadata['preferred_instruments']}")
        print(f"      windows:      {s.metadata['time_windows'] or 'any'}")
        print(f"      correlation:  {s.metadata['correlation_requirement']}")
        if s.metadata.get("context_avoid"):
            print(f"      avoid:        {s.metadata['context_avoid']}")
        if s.metadata.get("context_required"):
            print(f"      required:     {s.metadata['context_required']}")
        thesis = s.metadata.get('thesis', '')
        if thesis:
            print(f"      thesis:       {thesis[:120]}...")



def mode_monitor(args: list) -> None:
    """Delegate all monitor flags to monitor.py CLI."""
    import subprocess as _sp
    _sp.run([sys.executable, "monitor.py"] + args)


def mode_plan(args: list) -> None:
    """Show a dollar-denominated PositionPlan for N contracts."""
    from dataclasses import dataclass
    from ict_engine import load_config as _lc
    from position_manager import PositionManager

    instrument = args[0].upper() if args else "NQ"
    contracts  = int(args[1]) if len(args) > 1 else 1
    direction  = args[2].upper() if len(args) > 2 else "LONG"

    config = _lc("ict_config_v2.json")
    pm     = PositionManager(config)
    spec   = pm.spec(instrument)
    pv     = spec["point_value"]

    risk_map = {"NQ": 40, "MNQ": 40, "ES": 15, "MES": 15, "YM": 150, "MYM": 150}
    risk_pts = risk_map.get(instrument, 40)
    entry    = {"NQ": 19_600.0, "MNQ": 19_600.0,
                "ES": 5_800.0,  "MES": 5_800.0,
                "YM": 38_000.0, "MYM": 38_000.0}.get(instrument, 19_600.0)
    sign     = 1 if direction == "LONG" else -1

    class _Sig:
        def __init__(self):
            self.signal_id   = f"PLAN_{instrument}"
            self.direction   = direction
            self.entry       = entry
            self.stop        = entry - sign * risk_pts
            self.confidence  = 80.0
            self.risk_points = float(risk_pts)
            self.targets     = None

    plan = pm.build_plan(_Sig(), instrument, contracts=contracts)

    print(f"\n{'='*62}")
    print(f"  POSITION PLAN  {instrument}  {contracts} contract(s)  {direction}")
    print(f"{'='*62}")
    print(f"  Point value:       ${pv:.2f} / point")
    print(f"  Tick size:         {spec['tick_size']}")
    print(f"  Risk (this trade): ${plan.risk_dollars:,.0f}"
          f"  ({plan.risk_points}pts x ${pv} x {contracts}c)")
    print(f"  Risk per contract: ${plan.risk_per_contract:,.0f}")
    print(f"  Free-run trigger:  +{plan.free_run_trigger - plan.entry:.1f}pts"
          f"  (stop moves to BE here)")
    print(f"\n  {'Target':<8} {'Pts':>7} {'$/contract':>12} {'Total $':>10} {'Contracts out':>15}")
    print(f"  {'─'*56}")
    for t in plan.targets:
        pnl_per = t.pnl_points * pv
        pnl_tot = pnl_per * t.contracts_out if t.contracts_out > 0 else 0
        print(f"  {t.label:<8} {t.pnl_points:>7.1f} {pnl_per:>12,.0f}"
              f" {pnl_tot:>10,.0f} {t.contracts_out:>15}")
    print(f"\n  Trail mode: {plan.trail_mode}   ATR multiplier: {plan.trail_atr_mult}")
    print()

def mode_daily() -> None:
    import sys as _sys, daily_update
    # Remove the positional 'daily' from sys.argv so daily_update's
    # argparse only sees flags like --no-fetch, --backtest, --provider
    _orig = _sys.argv[:]
    _sys.argv = [_sys.argv[0]] + [a for a in _sys.argv[2:]]
    try:
        daily_update.main()
    finally:
        _sys.argv = _orig


# =====================================================================
# Pretty-printer
# =====================================================================

def _print_signal(sig: TradingSignal) -> None:
    print(f"\n┌{'─'*66}┐")
    print(f"│ {sig.setup_type[:64]:<64} │")
    line = f" {sig.direction}  ·  {sig.instrument}  ·  conf {sig.confidence}/100"
    print(f"│{line:<66}│")
    print(f"├{'─'*66}┤")
    print(f"│ Entry: {sig.entry}   Stop: {sig.stop}   Risk: {sig.risk_points} pts")
    if hasattr(sig, "session_window") and sig.session_window:
        print(f"│ Window: {sig.session_window}")
    if hasattr(sig, "near_news_event") and sig.near_news_event:
        print(f"│ ⚠ News: {sig.near_news_event}")
    if hasattr(sig, "relative_volume") and sig.relative_volume:
        print(f"│ RelVol: {sig.relative_volume}x average")
    print(f"│ Targets:")
    for t in sig.targets:
        print(f"│   {t['ratio']}  →  {t['level']}  (exit {t['exit_pct']}%)")
    if sig.notes:
        print(f"│ Notes:")
        for n in sig.notes:
            if n: print(f"│   ↳ {n[:100]}")
    print(f"└{'─'*66}┘")

    fname = f"signal_{sig.signal_id}.json"
    with open(fname, "w") as f:
        json.dump(sig.to_dict(), f, indent=2, default=str)
    print(f"  → saved to {fname}")


# =====================================================================
# Entry
# =====================================================================

USAGE = """
Usage:
    python main.py live [symbol] [interval] [instrument]
        → v2-style single-TF scan (default: NQ=F 5m NQ)

    python main.py mtf-live [instrument]
        → v3 multi-TF + correlation + plugin setups
        example: python main.py mtf-live NQ

    python main.py backtest [symbol] [interval] [instrument] [period]
        → walk-forward backtest
        example: python main.py backtest ES=F 5m ES 30d

    python main.py ai <signal_file.json> [provider|consensus]
        → AI validation (claude/gemini/chatgpt/copilot)

    python main.py setups
        → list all registered plugin setups

    python main.py daily [--backtest]
        → full daily workflow

    python main.py monitor [flags]
        → trade monitor / validation table (pass any monitor.py flags)
        examples: python main.py monitor --html report.html
                  python main.py monitor --pending
                  python main.py monitor --validate 42 ok

    python main.py plan [instrument] [contracts] [LONG|SHORT]
        → dollar P&L plan for N contracts
        example:  python main.py plan NQ 2 LONG

Env vars for AI:
    ANTHROPIC_API_KEY, GOOGLE_API_KEY, OPENAI_API_KEY,
    COPILOT_API_KEY + COPILOT_ENDPOINT
"""


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(USAGE); sys.exit(0)

    mode = sys.argv[1].lower()
    args = sys.argv[2:]

    if mode == "live":
        mode_live(symbol=args[0] if len(args) > 0 else "NQ=F",
                  interval=args[1] if len(args) > 1 else "5m",
                  instrument=args[2] if len(args) > 2 else "NQ")
    elif mode == "mtf-live":
        mode_mtf_live(instrument=args[0] if args else "NQ")
    elif mode == "backtest":
        mode_backtest(symbol=args[0] if len(args) > 0 else "NQ=F",
                      interval=args[1] if len(args) > 1 else "5m",
                      instrument=args[2] if len(args) > 2 else "NQ",
                      period=args[3] if len(args) > 3 else "30d")
    elif mode == "ai":
        if not args:
            print("Need: python main.py ai <signal_file.json> [provider|consensus]")
            sys.exit(1)
        third = args[1] if len(args) > 1 else "claude"
        mode_ai(args[0], provider=third, consensus=(third == "consensus"))
    elif mode == "setups":
        mode_setups()
    elif mode == "daily":
        mode_daily()
    elif mode == "monitor":
        mode_monitor(args)
    elif mode == "plan":
        mode_plan(args)
    else:
        print(USAGE)
