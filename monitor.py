"""
monitor.py
==========
Trade monitor: terminal table + HTML report for manual validation.

Usage:
    python monitor.py                          # terminal table, all trades
    python monitor.py --session live           # live trades only
    python monitor.py --session backtest       # backtest trades only
    python monitor.py --instrument NQ          # filter by instrument
    python monitor.py --pending                # only trades pending validation
    python monitor.py --html monitor.html      # export rich HTML report
    python monitor.py --validate 42 ok         # mark trade 42 as validated
    python monitor.py --validate 43 flag "Bad fill price"
    python monitor.py --stats                  # summary stats only
    python monitor.py --events 42              # show audit trail for trade 42
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, date
from pathlib import Path
from typing import List, Dict, Optional

sys.path.insert(0, str(Path(__file__).parent))
from trade_logger import TradeLogger

DB_PATH = str(Path(__file__).parent / "trades.db")


# ─────────────────────────────────────────────────────────────────────────────
# COLOURS (ANSI — skip on Windows cmd)
# ─────────────────────────────────────────────────────────────────────────────

USE_COLOR = sys.stdout.isatty() and os.name != "nt"

def _c(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if USE_COLOR else text

def green(t):  return _c(t, "32")
def red(t):    return _c(t, "31")
def yellow(t): return _c(t, "33")
def cyan(t):   return _c(t, "36")
def bold(t):   return _c(t, "1")
def dim(t):    return _c(t, "2")


# ─────────────────────────────────────────────────────────────────────────────
# FORMATTING HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def _fmt_r(r) -> str:
    if r is None: return dim("—")
    r = float(r)
    s = f"{r:+.2f}R"
    return green(s) if r > 0 else red(s) if r < 0 else s

def _fmt_usd(v) -> str:
    if v is None: return dim("—")
    v = float(v)
    s = f"${v:+,.0f}"
    return green(s) if v > 0 else red(s) if v < 0 else s

def _fmt_pts(v) -> str:
    if v is None: return dim("—")
    return f"{float(v):+.1f}pts"

def _fmt_ts(ts_str) -> str:
    if not ts_str: return dim("—")
    try:
        dt = datetime.fromisoformat(ts_str)
        return dt.strftime("%m-%d %H:%M")
    except Exception:
        return str(ts_str)[:10]

def _fmt_dir(d) -> str:
    if d == "LONG":  return green("▲ LONG ")
    if d == "SHORT": return red("▼ SHORT")
    return d or dim("—")

def _fmt_reason(r) -> str:
    if not r: return dim("—")
    if "STOP" in r:    return red(r)
    if "TARGET" in r:  return green(r)
    if "TRAIL" in r:   return yellow(r)
    return r

def _fmt_valid(v) -> str:
    if v == 1: return green("✓ ok")
    if v == 2: return red("⚑ flag")
    return yellow("● pending")

def _fmt_state(t) -> str:
    if t.get("exit_price") is None:
        return cyan("OPEN")
    return "CLOSED"


# ─────────────────────────────────────────────────────────────────────────────
# TERMINAL TABLE
# ─────────────────────────────────────────────────────────────────────────────

def print_monitor_table(trades: List[Dict], title: str = "") -> None:
    if not trades:
        print(f"  No trades found.")
        return

    COL_W = [5, 8, 8, 7, 10, 10, 8, 6, 8, 9, 8, 9, 8, 10]
    HEADERS = [
        "ID", "Instrument", "Entry", "Dir", "Setup",
        "Entry Time", "Exit Time", "Sess", "Contracts",
        "Exit Reason", "R-Mult", "P&L Pts", "P&L $", "Validated"
    ]

    def row_str(cells):
        return "  " + "  ".join(str(c)[:w].ljust(w) for c, w in zip(cells, COL_W))

    sep = "  " + "─" * (sum(COL_W) + len(COL_W) * 2)

    print(f"\n{bold('═' * 78)}")
    print(f"  {bold('ICT TRADE MONITOR')}  {dim(title)}  "
          f"{dim(datetime.now().strftime('%Y-%m-%d %H:%M'))}")
    print(bold("═" * 78))
    print(row_str(HEADERS))
    print(sep)

    for t in trades:
        setup = (t.get("setup_type") or "")[:8]
        sess  = (t.get("session_window") or "")[:6]
        cells = [
            t["id"],
            t["instrument"],
            t.get("entry_price", "—"),
            _fmt_dir(t["direction"]),
            setup,
            _fmt_ts(t.get("entry_time")),
            _fmt_ts(t.get("exit_time")),
            sess,
            t.get("contracts", 1),
            _fmt_reason(t.get("exit_reason")),
            _fmt_r(t.get("r_multiple")),
            _fmt_pts(t.get("pnl_points")),
            _fmt_usd(t.get("pnl_dollars")),
            _fmt_valid(t.get("manual_validated", 0)),
        ]
        print(row_str(cells))

    print(sep)
    closed = [t for t in trades if t.get("exit_price") is not None]
    wins   = [t for t in closed if (t.get("r_multiple") or 0) > 0]
    total_usd = sum(t.get("pnl_dollars") or 0 for t in closed)
    total_r   = sum(t.get("r_multiple")  or 0 for t in closed)
    wr = f"{len(wins)/len(closed)*100:.0f}%" if closed else "—"

    print(f"\n  {bold('Summary:')}  {len(trades)} trades "
          f"({len(closed)} closed, {len(trades)-len(closed)} open)  "
          f"Win rate: {green(wr)}  "
          f"Total R: {_fmt_r(round(total_r,2))}  "
          f"Total $: {_fmt_usd(round(total_usd,2))}")
    pending = sum(1 for t in closed if t.get("manual_validated",0) == 0)
    if pending:
        print(f"  {yellow(f'⚠ {pending} closed trades pending manual validation')}")
    print()


# ─────────────────────────────────────────────────────────────────────────────
# EVENTS TABLE (audit trail for one trade)
# ─────────────────────────────────────────────────────────────────────────────

def print_events_table(trade_id: int, log: TradeLogger) -> None:
    trades = log.get_all()
    trade = next((t for t in trades if t["id"] == trade_id), None)
    if not trade:
        print(f"  Trade #{trade_id} not found.")
        return

    events = log.get_events(trade_id)
    print(f"\n{bold('═'*70)}")
    print(f"  Trade #{trade_id} — {trade['instrument']} "
          f"{trade['direction']}  "
          f"entry={trade.get('entry_price')}  "
          f"stop={trade.get('initial_stop')}")
    print(f"  Setup: {trade.get('setup_type','?')}  "
          f"Confidence: {trade.get('confidence','?')}  "
          f"Session: {trade.get('session_window','?')}")
    print(bold("─"*70))
    print(f"  {'Time':<16} {'State':<12} {'Trigger':<22} {'Price':>8} "
          f"{'New Stop':>9} {'Contracts':>9} {'P&L pts':>8} {'Note'}")
    print("  " + "─"*66)
    for e in events:
        print(f"  {_fmt_ts(e['ts']):<16} "
              f"{(e.get('to_state') or ''):<12} "
              f"{(e.get('event_type') or ''):<22} "
              f"{(e.get('price') or 0):>8.2f} "
              f"{(e.get('new_stop') or 0):>9.2f} "
              f"{(e.get('contracts') or 0):>9} "
              f"{(e.get('pnl_pts') or 0):>+8.1f} "
              f"{(e.get('note') or '')[:30]}")
    print(f"\n  Result: {_fmt_reason(trade.get('exit_reason'))}  "
          f"R={_fmt_r(trade.get('r_multiple'))}  "
          f"P&L={_fmt_usd(trade.get('pnl_dollars'))}\n")


# ─────────────────────────────────────────────────────────────────────────────
# STATS DASHBOARD
# ─────────────────────────────────────────────────────────────────────────────

def print_stats(log: TradeLogger) -> None:
    print(f"\n{bold('═'*60)}")
    print(f"  {bold('PERFORMANCE SUMMARY')}")
    print(bold("─"*60))
    for session in ("backtest", "paper", "live"):
        stats = log.summary_stats(session_type=session)
        if stats.get("total", 0) == 0:
            continue
        print(f"\n  {cyan(session.upper())}")
        print(f"    Trades:        {stats['total']}")
        print(f"    Win Rate:      {green(str(stats['win_rate_pct']) + '%')}")
        print(f"    Profit Factor: {stats['profit_factor']}")
        print(f"    Total R:       {_fmt_r(stats['total_r'])}")
        print(f"    Avg R/trade:   {_fmt_r(stats['avg_r'])}")
        print(f"    Total P&L:     {_fmt_usd(stats['total_pnl_usd'])}")
        print(f"    Avg P&L:       {_fmt_usd(stats['avg_pnl_usd'])}")
        if stats.get("pending_validation"):
            print(f"    {yellow('Pending validation: ' + str(stats['pending_validation']))}")
    print()


# ─────────────────────────────────────────────────────────────────────────────
# HTML REPORT
# ─────────────────────────────────────────────────────────────────────────────

def export_html(trades: List[Dict], log: TradeLogger, path: str) -> None:
    stats_bt   = log.summary_stats("backtest")
    stats_live = log.summary_stats("live")
    generated  = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def _badge(val, v):
        if v is None: return '<span class="na">—</span>'
        v = float(v)
        cls = "pos" if v > 0 else "neg" if v < 0 else "zero"
        return f'<span class="{cls}">{val}</span>'

    def _valid_badge(v):
        if v == 1: return '<span class="ok">✓ ok</span>'
        if v == 2: return '<span class="flag">⚑ flag</span>'
        return '<span class="pending">● pending</span>'

    def _dir_badge(d):
        cls = "long" if d == "LONG" else "short"
        arrow = "▲" if d == "LONG" else "▼"
        return f'<span class="{cls}">{arrow} {d}</span>'

    def _reason_badge(r):
        if not r: return '<span class="na">—</span>'
        cls = "neg" if "STOP" in r else "pos" if "TARGET" in r else "trail"
        return f'<span class="{cls}">{r}</span>'

    rows_html = ""
    for t in trades:
        r = t.get("r_multiple")
        usd = t.get("pnl_dollars")
        row_cls = ("win" if (r or 0) > 0 else "loss" if (r or 0) < 0 else "open"
                   if not t.get("exit_price") else "")
        rows_html += f"""
        <tr class="{row_cls}" data-id="{t['id']}" data-inst="{t['instrument']}"
            data-sess="{t.get('session_type','')}" data-valid="{t.get('manual_validated',0)}">
          <td>{t['id']}</td>
          <td>{t.get('session_type','')}</td>
          <td><b>{t['instrument']}</b></td>
          <td>{_dir_badge(t['direction'])}</td>
          <td title="{t.get('setup_type','')}">{(t.get('setup_type') or '')[:20]}</td>
          <td>{t.get('contracts',1)}</td>
          <td>{t.get('entry_price','—')}</td>
          <td>{t.get('initial_stop','—')}</td>
          <td>{_fmt_ts(t.get('entry_time'))}</td>
          <td>{_fmt_ts(t.get('exit_time'))}</td>
          <td>{t.get('exit_price') or '—'}</td>
          <td>{_reason_badge(t.get('exit_reason'))}</td>
          <td>{_badge(f"{r:+.2f}R" if r is not None else "—", r)}</td>
          <td>{_badge(f"${usd:+,.0f}" if usd is not None else "—", usd)}</td>
          <td>{t.get('htf_alignment','')}</td>
          <td>{t.get('session_window','')}</td>
          <td>{_valid_badge(t.get('manual_validated',0))}</td>
          <td class="note">{t.get('validation_note','')}</td>
        </tr>"""

    def _stat(stats, key, fmt="{}"):
        v = stats.get(key, "—")
        return fmt.format(v) if v != "—" else "—"

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ICT Trade Monitor</title>
<style>
  :root {{
    --bg: #0d1117; --surface: #161b22; --border: #30363d;
    --text: #c9d1d9; --muted: #6e7681;
    --green: #3fb950; --red: #f85149; --yellow: #d29922;
    --blue: #58a6ff; --purple: #bc8cff;
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ background: var(--bg); color: var(--text);
          font: 13px/1.5 'Segoe UI', system-ui, sans-serif; padding: 24px; }}
  h1 {{ color: var(--blue); font-size: 20px; margin-bottom: 4px; }}
  .meta {{ color: var(--muted); font-size: 12px; margin-bottom: 24px; }}
  .stats-grid {{ display: grid; grid-template-columns: repeat(auto-fill,minmax(280px,1fr));
                  gap: 16px; margin-bottom: 28px; }}
  .stat-card {{ background: var(--surface); border: 1px solid var(--border);
                border-radius: 8px; padding: 16px; }}
  .stat-card h3 {{ color: var(--blue); font-size: 13px; text-transform: uppercase;
                   letter-spacing: .05em; margin-bottom: 12px; }}
  .stat-row {{ display: flex; justify-content: space-between; font-size: 12px;
               padding: 3px 0; border-bottom: 1px solid var(--border); }}
  .stat-row:last-child {{ border: none; }}
  .stat-val {{ font-weight: 600; }}
  .filters {{ display: flex; gap: 10px; margin-bottom: 16px; flex-wrap: wrap; }}
  .filters select, .filters input {{
    background: var(--surface); border: 1px solid var(--border); border-radius: 6px;
    color: var(--text); padding: 6px 10px; font-size: 12px; cursor: pointer; }}
  .tbl-wrap {{ overflow-x: auto; border-radius: 8px;
               border: 1px solid var(--border); }}
  table {{ border-collapse: collapse; width: 100%; min-width: 1100px; }}
  th {{ background: var(--surface); color: var(--muted); font-size: 11px;
        text-transform: uppercase; letter-spacing: .05em;
        padding: 10px 8px; text-align: left; position: sticky; top: 0;
        cursor: pointer; user-select: none; }}
  th:hover {{ color: var(--text); }}
  td {{ padding: 8px 8px; font-size: 12px; border-bottom: 1px solid var(--border); }}
  tr.win td {{ background: rgba(63,185,80,.04); }}
  tr.loss td {{ background: rgba(248,81,73,.04); }}
  tr.open td {{ background: rgba(88,166,255,.04); }}
  tr:hover td {{ background: rgba(255,255,255,.04); }}
  .pos {{ color: var(--green); font-weight: 600; }}
  .neg {{ color: var(--red); font-weight: 600; }}
  .trail {{ color: var(--yellow); }}
  .zero {{ color: var(--muted); }}
  .na {{ color: var(--muted); }}
  .long {{ color: var(--green); font-weight: 600; }}
  .short {{ color: var(--red); font-weight: 600; }}
  .ok {{ color: var(--green); }}
  .flag {{ color: var(--red); }}
  .pending {{ color: var(--yellow); }}
  .note {{ color: var(--muted); font-style: italic; max-width: 180px;
           white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  #trade-count {{ color: var(--muted); font-size: 12px; }}
</style>
</head>
<body>
<h1>🎯 ICT Trade Monitor</h1>
<p class="meta">Generated: {generated} &nbsp;|&nbsp; {len(trades)} trades total</p>

<div class="stats-grid">
  <div class="stat-card">
    <h3>📊 Backtest</h3>
    <div class="stat-row"><span>Trades</span><span class="stat-val">{_stat(stats_bt,'total')}</span></div>
    <div class="stat-row"><span>Win Rate</span><span class="stat-val">{_stat(stats_bt,'win_rate_pct','{}%')}</span></div>
    <div class="stat-row"><span>Profit Factor</span><span class="stat-val">{_stat(stats_bt,'profit_factor')}</span></div>
    <div class="stat-row"><span>Total R</span><span class="stat-val">{_stat(stats_bt,'total_r','{:+.2f}R')}</span></div>
    <div class="stat-row"><span>Total P&amp;L</span><span class="stat-val">{_stat(stats_bt,'total_pnl_usd','${:+,.0f}')}</span></div>
  </div>
  <div class="stat-card">
    <h3>🔴 Live</h3>
    <div class="stat-row"><span>Trades</span><span class="stat-val">{_stat(stats_live,'total')}</span></div>
    <div class="stat-row"><span>Win Rate</span><span class="stat-val">{_stat(stats_live,'win_rate_pct','{}%')}</span></div>
    <div class="stat-row"><span>Profit Factor</span><span class="stat-val">{_stat(stats_live,'profit_factor')}</span></div>
    <div class="stat-row"><span>Total R</span><span class="stat-val">{_stat(stats_live,'total_r','{:+.2f}R')}</span></div>
    <div class="stat-row"><span>Total P&amp;L</span><span class="stat-val">{_stat(stats_live,'total_pnl_usd','${:+,.0f}')}</span></div>
  </div>
  <div class="stat-card">
    <h3>✅ Validation</h3>
    <div class="stat-row"><span>Pending</span><span class="stat-val pending">{sum(1 for t in trades if t.get('manual_validated',0)==0 and t.get('exit_price'))}</span></div>
    <div class="stat-row"><span>Validated OK</span><span class="stat-val ok">{sum(1 for t in trades if t.get('manual_validated')==1)}</span></div>
    <div class="stat-row"><span>Flagged</span><span class="stat-val flag">{sum(1 for t in trades if t.get('manual_validated')==2)}</span></div>
  </div>
</div>

<div class="filters">
  <select id="filt-sess" onchange="applyFilters()">
    <option value="">All Sessions</option>
    <option value="backtest">Backtest</option>
    <option value="live">Live</option>
    <option value="paper">Paper</option>
  </select>
  <select id="filt-inst" onchange="applyFilters()">
    <option value="">All Instruments</option>
    <option value="NQ">NQ</option>
    <option value="ES">ES</option>
    <option value="YM">YM</option>
    <option value="MNQ">MNQ</option>
    <option value="MES">MES</option>
  </select>
  <select id="filt-valid" onchange="applyFilters()">
    <option value="">All Validation</option>
    <option value="0">Pending</option>
    <option value="1">OK</option>
    <option value="2">Flagged</option>
  </select>
  <span id="trade-count"></span>
</div>

<div class="tbl-wrap">
<table id="trade-table">
<thead><tr>
  <th onclick="sortBy(0)">ID ⇅</th>
  <th onclick="sortBy(1)">Session</th>
  <th onclick="sortBy(2)">Instrument</th>
  <th onclick="sortBy(3)">Dir</th>
  <th>Setup</th>
  <th onclick="sortBy(5)">Contracts</th>
  <th onclick="sortBy(6)">Entry</th>
  <th>Stop</th>
  <th onclick="sortBy(8)">Entry Time</th>
  <th onclick="sortBy(9)">Exit Time</th>
  <th>Exit Price</th>
  <th>Exit Reason</th>
  <th onclick="sortBy(12)">R-Multiple ⇅</th>
  <th onclick="sortBy(13)">P&amp;L $ ⇅</th>
  <th>HTF Align</th>
  <th>Window</th>
  <th onclick="sortBy(16)">Valid</th>
  <th>Note</th>
</tr></thead>
<tbody>{rows_html}</tbody>
</table>
</div>

<script>
function applyFilters(){{
  const sess  = document.getElementById('filt-sess').value;
  const inst  = document.getElementById('filt-inst').value;
  const valid = document.getElementById('filt-valid').value;
  let shown = 0;
  document.querySelectorAll('#trade-table tbody tr').forEach(r=>{{
    const ok = (!sess  || r.dataset.sess  === sess)  &&
               (!inst  || r.dataset.inst  === inst)  &&
               (!valid || r.dataset.valid === valid);
    r.style.display = ok ? '' : 'none';
    if (ok) shown++;
  }});
  document.getElementById('trade-count').textContent = shown + ' trades shown';
}}
function sortBy(col){{
  const tbody = document.querySelector('#trade-table tbody');
  const rows = Array.from(tbody.querySelectorAll('tr'));
  const dir = tbody.dataset.sortDir === 'asc' ? -1 : 1;
  tbody.dataset.sortDir = dir === 1 ? 'asc' : 'desc';
  rows.sort((a,b)=>{{
    const av = a.cells[col]?.textContent.trim() || '';
    const bv = b.cells[col]?.textContent.trim() || '';
    const an = parseFloat(av.replace(/[^0-9.+-]/g,''));
    const bn = parseFloat(bv.replace(/[^0-9.+-]/g,''));
    if(!isNaN(an)&&!isNaN(bn)) return (an-bn)*dir;
    return av.localeCompare(bv)*dir;
  }});
  rows.forEach(r=>tbody.appendChild(r));
}}
applyFilters();
</script>
</body></html>"""

    Path(path).write_text(html, encoding="utf-8")
    print(f"  ✓ HTML report → {path}  ({len(trades)} trades)")


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="ICT Trade Monitor")
    parser.add_argument("--db",         default=DB_PATH)
    parser.add_argument("--session",    choices=["backtest","live","paper"])
    parser.add_argument("--instrument", help="Filter by instrument, e.g. NQ")
    parser.add_argument("--from-date",  help="YYYY-MM-DD")
    parser.add_argument("--to-date",    help="YYYY-MM-DD")
    parser.add_argument("--pending",    action="store_true",
                        help="Show only trades pending validation")
    parser.add_argument("--closed",     action="store_true",
                        help="Show only closed trades")
    parser.add_argument("--stats",      action="store_true",
                        help="Show performance summary stats")
    parser.add_argument("--events",     type=int, metavar="TRADE_ID",
                        help="Show full audit trail for a trade")
    parser.add_argument("--validate",   nargs="+", metavar=("TRADE_ID", "STATUS"),
                        help="Mark trade: --validate 42 ok | --validate 42 flag 'bad fill'")
    parser.add_argument("--html",       metavar="OUTPUT.html",
                        help="Export rich HTML monitor report")
    parser.add_argument("--csv",        metavar="OUTPUT.csv",
                        help="Export CSV of trades")

    args = parser.parse_args()
    log  = TradeLogger(args.db)

    # Validation command
    if args.validate:
        tid    = int(args.validate[0])
        status = args.validate[1].lower() if len(args.validate) > 1 else "ok"
        note   = args.validate[2] if len(args.validate) > 2 else ""
        code   = 1 if status == "ok" else 2 if status in ("flag","flagged") else 0
        log.validate_trade(tid, code, note)
        print(f"  ✓ Trade #{tid} marked as: {status}")
        return

    # Events audit trail
    if args.events:
        print_events_table(args.events, log)
        return

    # Stats only
    if args.stats:
        print_stats(log)
        return

    # Fetch trades
    trades = log.get_all(
        session_type=args.session,
        instrument=args.instrument,
        from_date=args.from_date,
        to_date=args.to_date,
        only_closed=args.closed,
        only_pending_validation=args.pending,
    )

    # CSV export
    if args.csv:
        result = log.export_csv(
            args.csv,
            session_type=args.session,
            instrument=args.instrument,
        )
        print(f"  {result}")
        return

    # HTML export
    if args.html:
        export_html(trades, log, args.html)
        return

    # Terminal table
    title_parts = []
    if args.session:    title_parts.append(args.session)
    if args.instrument: title_parts.append(args.instrument)
    if args.pending:    title_parts.append("pending validation")
    title = " · ".join(title_parts) if title_parts else "all trades"

    print_monitor_table(trades, title)
    print_stats(log)


if __name__ == "__main__":
    main()
