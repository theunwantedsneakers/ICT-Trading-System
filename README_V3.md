# ICT Trading System v3 — Multi-Timeframe + Plugin Setups

The same engine as v2, plus three things that compound: **multi-timeframe alignment**,
**a plugin system for new trade ideas**, and **a daily update workflow** that keeps
you re-evaluating instead of running stale rules.

v1 was the encyclopedia. v2 was the system. **v3 is the studio** — you write new
setups as small Python files and the engine picks them up automatically.

---

## What changed from v2

| v2 | v3 |
|---|---|
| Single timeframe (5m only) | 5m / 15m / 1h / 4h with HTF alignment scoring |
| All setups hard-coded in `find_signals()` | Setups are auto-discovered plugin files |
| No correlation between NQ/ES/YM | Cross-instrument leader/laggard/divergence analysis |
| Engine ignores world events | Daily context file with tags, earnings, geopolitics |
| Run when you remember | `daily_update.py` workflow with checkpoint reminders |

The full v2 system is still here and works exactly the same way. v3 is purely
additive — `live`, `backtest`, and `ai` modes haven't changed.

---

## The eleven files

```
ict_v3/
├── ict_config_v2.json              ← config (volume windows, FOMC, blackouts)
├── ict_engine.py                   ← primitives: ICTEngine, VolumeProfile, EconomicCalendar
├── mtf_engine.py                   ← MTFData, MultiTimeframeAnalysis, SetupRunner   ★ new
├── correlation.py                  ← CorrelationReport (NQ/ES/YM)                   ★ new
├── context.py                      ← DailyContext loader                            ★ new
├── ai_providers.py                 ← Claude / Gemini / ChatGPT / Copilot
├── backtester.py                   ← walk-forward backtest + reports
├── main.py                         ← CLI (six modes)
├── daily_update.py                 ← morning workflow                                ★ new
├── daily_context.json              ← editable real-world context                     ★ new
├── README_V3.md                    ← this file
└── setups/                                                                           ★ new
    ├── __init__.py                 ← auto-discovery
    ├── base.py                     ← BaseSetup + metadata template
    ├── _template.py                ← copy-me starter for new setups
    ├── bullish_fvg_nested.py       ← LONG + SHORT versions
    ├── liquidity_sweep_reversal.py ← stop-hunt + reclaim
    └── correlation_divergence.py   ← NQ-leads-ES rotation play
```

---

## Quick install

```bash
pip install yfinance                              # minimum
pip install anthropic openai google-generativeai  # AI providers (optional)
```

---

## The six commands

```bash
python main.py live [SYMBOL] [INTERVAL] [INSTRUMENT]
python main.py mtf-live [INSTRUMENT]              # ★ new
python main.py backtest [SYMBOL] [INTERVAL] [INSTRUMENT] [PERIOD]
python main.py ai <signal.json> [PROVIDER|consensus]
python main.py setups                              # ★ new
python main.py daily [--backtest]                  # ★ new
```

---

## 1. Multi-timeframe alignment

The engine now reads **5m / 15m / 1h / 4h** for every instrument. A 5m setup gets
a confidence boost for each higher TF that confirms its direction:

```
Multi-TF bias for NQ:
  5m     bullish    OBs=36  FVGs=4
  15m    bullish    OBs=22  FVGs=2
  1h     bullish    OBs=8   FVGs=1
  4h     bullish    OBs=2   FVGs=0
```

You can build the higher TFs from a single 5m feed (`MTFData.from_5m(...)` aggregates),
or pass each TF separately if you have native 1h/4h data.

The `alignment_score(ltf, direction)` method tells any setup how many higher TFs
agree:

```python
align = mtf.alignment_score("5m", "LONG")
# {"agreed": 3, "total": 3, "pct": 100, "breakdown": {"15m": ..., "1h": ..., "4h": ...}}
```

`BaseSetup._build_signal()` automatically adds `+5 confidence per HTF that agrees`,
so a 5m signal with all three higher TFs confirming gets +15 over its base score.

**Why it matters:** a 5m FVG with H1 fighting it is a low-quality scalp. A 5m FVG
with 15m/1h/4h all bullish is the textbook ICT setup.

---

## 2. The plugin pattern

This is the architectural change. The engine no longer knows about specific setups —
it knows about **primitives** (FVGs, order blocks, structure, swings). Setups
are Python files that combine those primitives.

A setup is a class:

```python
class BullishFVGNested(BaseSetup):
    name = "Bullish FVG Nested in H1 FVG"
    direction = "LONG"
    timeframe = "5m"
    htf_required = "1h"

    metadata = {
        "thesis": "H1 bullish FVG marks institutional buying...",
        "time_windows": ["rth_open_peak", "morning_session"],
        "preferred_instruments": ["NQ", "ES", "YM"],
        "correlation_requirement": "majority_aligned",
        "context_avoid": ["fomc_week"],
        ...
    }

    def detect(self, mtf, correlation, context, instrument):
        # logic here
        return self._build_signal(mtf, "LONG", entry, stop, instrument,
                                   reason="...", confidence_base=75)
```

Drop it in `setups/`. Restart. Done. The auto-discoverer finds it.

```bash
$ python main.py setups
  ▶ Bullish FVG Nested in H1 FVG
      class:        BullishFVGNested
      direction:    LONG
      timeframes:   ltf=5m htf=1h
      instruments:  ['NQ', 'ES', 'YM']
      windows:      ['rth_open_peak', 'morning_session', ...]
      correlation:  majority_aligned
      avoid:        ['fomc_week']
      thesis:       H1 bullish FVG marks institutional zone...
```

---

## 3. The "trade idea" template

`setups/_template.py` is a heavily-commented starter. Copy it:

```bash
cp setups/_template.py setups/my_great_idea.py
```

Then fill in the metadata block — this is the template you asked for:

| Field | What it captures |
|---|---|
| **`name`** | Display name (shown in logs and AI prompts) |
| **`direction`** | `LONG` / `SHORT` / `BOTH` |
| **`timeframe`** / **`htf_required`** | LTF for entry, HTF for confirmation |
| **`thesis`** | Plain-English **reason for entry** — fed to the AI validator |
| **`time_windows`** | When during the day the setup typically forms (matches volume window names) |
| **`preferred_instruments`** | Which of NQ / ES / YM applies |
| **`correlation_requirement`** | `all_aligned` / `majority_aligned` / `any` — your **cross-index correlation** rule |
| **`context_required`** / **`context_avoid`** / **`skip_if_earnings_for`** | **Real-world context** filters: tags, ticker earnings, macro themes |
| **`min_relative_volume`** | Volume confirmation threshold |
| **`author`** / **`added_date`** / **`tags`** | Bookkeeping for tracking what you added when |

Then write the `detect()` method. The base class gives you helpers so you barely
write any code:

```python
def detect(self, mtf, correlation, context, instrument):
    if mtf.structure("1h") != "bullish":
        return None
    if not correlation.majority_aligned("LONG"):
        return None
    
    # ... find your geometry ...
    
    return self._build_signal(
        mtf=mtf, direction="LONG",
        entry=entry, stop=stop,
        instrument=instrument,
        reason="my reason", confidence_base=75,
    )
```

`_build_signal` automatically:
- builds the signal_id
- computes 1:1, 2:1, 3:1, 5:1 targets
- adds the HTF alignment score to confidence
- attaches breakdown notes for the AI

---

## 4. Cross-instrument correlation

`CorrelationReport` watches NQ / ES / YM together and exposes:

```python
corr.all_aligned("LONG")        # all three moving up
corr.majority_aligned("LONG")   # 2 of 3 moving up
corr.leader()                   # which one is moving most
corr.divergence("NQ")           # 'leading_up' / 'lagging_down' / None
```

This unlocks setups that lean on cross-asset behavior. The included
`NQLeadsESLong` setup illustrates the pattern: when NQ is leading up but ES is
lagging with both H1-bullish, long ES at the nearest 5m FVG, expecting it to
catch up.

---

## 5. Daily context — the real world

`daily_context.json` is the file you edit each morning. It holds the things the
engine alone can't see:

```json
{
  "date": "2026-04-20",
  "macro_bias": "neutral",
  "tags": ["earnings_week", "fomc_week"],
  "earnings_today": ["NFLX"],
  "earnings_after_close": ["TSLA"],
  "geopolitical": ["US-China trade talks resuming"],
  "sector_themes": {"tech": "leading", "energy": "weak"},
  "notes": "Tesla AMC. Watch NQ reaction tomorrow."
}
```

Setups opt in or out:

```python
metadata = {
    "context_required": ["risk_on"],
    "context_avoid": ["fomc_week", "war_escalation"],
    "skip_if_earnings_for": ["NVDA"],   # skip NQ setups when NVDA reports today
}
```

The AI validator also reads `daily_context.json` so when it scores a trade it
knows you tagged today as `fomc_week` or noted "Middle East tensions elevated."
Same signal gets a different verdict on a calm day vs a war-escalation day —
that's the whole point.

---

## 6. The daily workflow

```bash
python main.py daily              # quick — context + events + MTF + scan
python main.py daily --backtest   # adds the rolling 30-day backtest
```

What it does, in order:

1. **Daily context check** — warns if `daily_context.json` is stale, prompts to update
2. **Today's high-impact events** — NFP / CPI / PPI / FOMC / Jobless Claims
3. **Load NQ / ES / YM** (10 days of 5m data via yfinance)
4. **Multi-TF bias table** — see at a glance which way each TF is leaning
5. **Cross-instrument correlation** — leader/laggard/divergence
6. **List registered setups** — shows what's currently loaded
7. **v3 setup scan** on the latest bar across all three instruments
8. **Optional rolling backtest** — 30-day performance per instrument

Sample output:

```
4.  MULTI-TIMEFRAME BIAS
  Instrument  5m          15m         1h          4h
  ─────────────────────────────────────────────────────────
  NQ          ▲ bullish   ▲ bullish   ─ neutral   ▲ bullish
  ES          ▲ bullish   ─ neutral   ─ neutral   ▲ bullish
  YM          ─ neutral   ▼ bearish   ▼ bearish   ─ neutral

5.  CROSS-INSTRUMENT CORRELATION (last 1h)
  NQ  ▲ +0.342%
  ES  ▲ +0.158%
  YM  ▼ -0.087%
  Leader: NQ
  YM divergence: lagging_up
```

That table tells you in five seconds: **NQ is leading, YM is fighting, ES is
following.** Long NQ first, ES on confluence, avoid YM. No code required.

---

## 7. Add a new setup in 5 minutes

The whole point of v3.

**Step 1.** Copy the template:
```bash
cp setups/_template.py setups/my_idea.py
```

**Step 2.** Edit the metadata — name, thesis, windows, instruments, context filters.

**Step 3.** Edit `detect()` — use `mtf.engine_for("5m")`, `mtf.engine_for("1h")`,
`mtf.alignment_score(...)`, `correlation.majority_aligned(...)`, `context.has_tag(...)`.
Return `self._build_signal(...)` when you find your pattern.

**Step 4.** Verify:
```bash
python main.py setups          # confirms your setup is loaded
python main.py mtf-live NQ     # scans for it on live data
```

**Step 5.** Backtest it:
```bash
python main.py backtest NQ=F 5m NQ 30d
```

That's it. No engine code touched.

---

## 8. The improvement loop

The point of "back-test frequently" is that the **best setup last month is rarely
the best setup this month.** Markets shift. Your edge has to too.

A reasonable rhythm:

| When | What |
|---|---|
| Each morning | `python main.py daily` — refresh context, see today's events |
| Each Friday | `python main.py daily --backtest` — see how the week's setups performed |
| Each month | Review `backtest_report_*.json` — promote winners, retire losers, write new ideas |
| When you spot a pattern | Copy `_template.py`, write the setup, backtest it, paper trade for 2 weeks |

The bookkeeping fields (`author`, `added_date`, `tags`) exist because over time
you'll have 20+ setups and need to know which to prune.

---

## 9. The honest limits

- **yfinance is free but 15-min delayed and limited to ~60 days of intraday history.**
  Fine for learning. For production, swap in IBKR/Databento/Polygon.
- **The economic calendar uses rule-based dates** (NFP first Friday, CPI ~2nd Wed)
  plus the hardcoded FOMC 2026 list. Real holidays shift things — for production
  hit a live API (Finnhub, FRED, FMP).
- **The daily context is manual.** That's a feature: it makes you read the news.
  But it also means you have to actually update it. Stale context produces bad signals.
- **Setups are Python — there's no sandbox.** Don't load setups from sources you
  don't trust. The auto-discoverer just runs whatever it finds.
- **Backtest realism depends on fill assumptions.** Default is 1-tick slippage,
  stop/target fills at the level when touched. Conservative real-world results
  will be 10-20% worse.
- **Synthetic-data backtests are useless.** Always test against real intraday data.

---

## 10. The default risk parameters

```
minimum confidence to alert:    65 / 100
high confidence threshold:      80 / 100
min relative volume:            0.8x (20-bar avg)
risk per trade:                 1.5% of account
max daily loss circuit breaker: 3.0%
max consecutive losses before halt: 3
slippage:                       1 tick
commission per RT:              $2.50
```

All in `ict_config_v2.json`. Tune for your account and risk tolerance.

---

## 11. Disclaimer

Trading futures carries substantial risk. The plugin pattern means you can encode
your own ideas — including bad ones. **Backtest every new setup on at least 12
months of real data, paper-trade it for at least 2 weeks, and only then risk
capital with micro contracts (MNQ / MES / MYM).**

The system tells you which setups have positive expectancy in *your* config on
*the data you ran it on*. It cannot tell you the future.
