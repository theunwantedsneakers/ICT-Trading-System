"""
news_fetcher.py — fetch market context via AI (web search) into JSON files.

TWO MODES:
  --weekly   Run once on Monday (or manually).
             Reads  : news_prompt_weekly.json
             Writes : weekly_context.json
             Content: earnings calendar, FOMC, sector themes, macro risks

  --daily    Run every weekday morning.
             Reads  : news_prompt_daily.json + custom_narrative.md
             Writes : daily_context.json + daily_context_merged.json
             Content: premarket, VIX, sector momentum, today earnings/events

USAGE:
  python news_fetcher.py --weekly [--provider claude] [--dry-run]
  python news_fetcher.py --daily  [--provider claude] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

# ---------------------------------------------------------------------------
# PATHS
# ---------------------------------------------------------------------------

BASE_DIR       = Path(__file__).parent
PROMPT_WEEKLY  = BASE_DIR / "news_prompt_weekly.json"
PROMPT_DAILY   = BASE_DIR / "news_prompt_daily.json"
NARRATIVE_FILE = BASE_DIR / "custom_narrative.md"
WEEKLY_OUT     = BASE_DIR / "weekly_context.json"
DAILY_OUT      = BASE_DIR / "daily_context.json"
MERGED_OUT     = BASE_DIR / "daily_context_merged.json"

LOGS_WEEKLY    = BASE_DIR / "logs" / "weekly"
LOGS_DAILY     = BASE_DIR / "logs" / "daily"

# Create log dirs on import (no crash on first run)
LOGS_WEEKLY.mkdir(parents=True, exist_ok=True)
LOGS_DAILY.mkdir(parents=True, exist_ok=True)

# ---------------------------------------------------------------------------
# CONFIG (reads ict_config.yaml when available, else env vars / ~/.ict_keys)
# ---------------------------------------------------------------------------

def _resolve_api_key(provider: str) -> Optional[str]:
    env_map = {
        "claude":  "ANTHROPIC_API_KEY",
        "gemini":  "GOOGLE_API_KEY",
        "chatgpt": "OPENAI_API_KEY",
        "copilot": "COPILOT_API_KEY",
    }
    # 1. env var
    key = os.getenv(env_map.get(provider, ""))
    if key:
        return key
    # 2. ~/.ict_keys
    home_keys = Path.home() / ".ict_keys"
    if home_keys.exists():
        for line in home_keys.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                if k.strip().lower() == env_map.get(provider, "").lower():
                    return v.strip()
    # 3. ict_config.yaml
    cfg_file = BASE_DIR / "ict_config.yaml"
    if cfg_file.exists():
        try:
            import yaml  # type: ignore
            cfg = yaml.safe_load(cfg_file.read_text()) or {}
            field = dict(
                claude="anthropic_api_key", gemini="google_api_key",
                chatgpt="openai_api_key", copilot="copilot_api_key"
            ).get(provider, "")
            val = cfg.get("ai", {}).get(field)
            if val:
                return str(val)
        except Exception:
            pass
    return None


def _preferred_provider() -> str:
    p = os.getenv("PREFERRED_PROVIDER", "")
    if p:
        return p
    cfg_file = BASE_DIR / "ict_config.yaml"
    if cfg_file.exists():
        try:
            import yaml  # type: ignore
            cfg = yaml.safe_load(cfg_file.read_text()) or {}
            return cfg.get("ai", {}).get("preferred_provider", "claude")
        except Exception:
            pass
    return "claude"


# ---------------------------------------------------------------------------
# PROMPT BUILDING
# ---------------------------------------------------------------------------

def load_prompt_file(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"Prompt file not found: {path}")
    with open(path) as f:
        return json.load(f)


def load_narrative() -> str:
    """Read custom_narrative.md, strip comment lines, return '' if blank."""
    if not NARRATIVE_FILE.exists():
        return ""
    lines = []
    for line in NARRATIVE_FILE.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s.startswith("#") or s.startswith("<!--") or s.endswith("-->"):
            continue
        lines.append(line)
    content = "\n".join(lines).strip()
    real = [l for l in content.splitlines() if l.strip() and not l.strip().startswith("##")]
    return content if real else ""


def _schema_to_template(schema: dict) -> str:
    def clean(obj):
        if isinstance(obj, dict):
            if "_type" in obj:
                return obj.get("_example")
            return {k: clean(v) for k, v in obj.items() if not k.startswith("_")}
        if isinstance(obj, list):
            return [clean(i) for i in obj]
        return obj
    return json.dumps(clean(schema), indent=2)


def _format_search_steps(steps: list) -> str:
    out = []
    for s in steps:
        out.append(f"Step {s['step']}: {s['goal']}")
        for q in s.get("queries", []):
            out.append(f"  • Search: \"{q}\"")
        out.append("")
    return "\n".join(out)


def build_prompt(prompt_cfg: dict, narrative: str = "") -> tuple[str, str]:
    """Return (system_prompt, user_prompt) ready to send to AI."""
    now      = datetime.now(ET)
    monday   = now - timedelta(days=now.weekday())
    friday   = monday + timedelta(days=4)

    subs = {
        "{{TODAY}}":              now.strftime("%A, %B %d, %Y"),
        "{{TODAY in YYYY-MM-DD}}": now.strftime("%Y-%m-%d"),
        "{{DAY_OF_WEEK}}":        now.strftime("%A"),
        "{{CURRENT_TIME}}":       now.strftime("%H:%M"),
        "{{THIS_WEEK}}":          f"{monday.strftime('%B %d')} – {friday.strftime('%B %d, %Y')}",
        "{{THIS_MONTH}}":         now.strftime("%B %Y"),
        "{{SEARCH_PLAN}}":        _format_search_steps(prompt_cfg.get("search_plan", [])),
        "{{CUSTOM_NARRATIVE}}":   narrative.strip() or "(No custom narrative — rely on web search only.)",
        "{{OUTPUT_SCHEMA}}":      _schema_to_template(prompt_cfg.get("output_schema", {})),
        "{{NOW in HH:MM:SS}}": now.strftime("%H:%M:%S"),
    }

    template = prompt_cfg.get("user_prompt_template", "{{TODAY}}\n{{SEARCH_PLAN}}\n{{OUTPUT_SCHEMA}}")
    user = template
    for placeholder, value in subs.items():
        user = user.replace(placeholder, value)
    # Second pass: search plan queries and schema examples may contain placeholders
    for placeholder, value in subs.items():
        user = user.replace(placeholder, value)

    system = prompt_cfg.get("system_prompt", "You are a market analyst. Return only JSON.")
    return system, user


# ---------------------------------------------------------------------------
# AI CALLERS
# ---------------------------------------------------------------------------

def call_claude(system: str, user: str, api_key: str) -> str:
    try:
        from anthropic import Anthropic  # type: ignore
    except ImportError:
        raise RuntimeError("pip install anthropic")
    client = Anthropic(api_key=api_key)
    msg = client.messages.create(
        model=os.getenv("CLAUDE_MODEL", "claude-haiku-4-5"),
        max_tokens=4096,
        system=system,
        tools=[{"type": "web_search_20250305", "name": "web_search"}],
        messages=[{"role": "user", "content": user}],
    )
    return "\n".join(b.text for b in msg.content if hasattr(b, "text") and b.text)


def call_gemini(system: str, user: str, api_key: str) -> str:
    try:
        import google.generativeai as genai  # type: ignore
    except ImportError:
        raise RuntimeError("pip install google-generativeai")
    genai.configure(api_key=api_key)
    model = genai.GenerativeModel(
        model_name=os.getenv("GEMINI_MODEL", "gemini-2.0-flash-exp"),
        system_instruction=system,
        tools="google_search_retrieval",
    )
    return model.generate_content(user).text


def call_chatgpt(system: str, user: str, api_key: str) -> str:
    try:
        from openai import OpenAI  # type: ignore
    except ImportError:
        raise RuntimeError("pip install openai")
    client = OpenAI(api_key=api_key)
    model = os.getenv("OPENAI_MODEL", "gpt-4o")
    try:
        resp = client.responses.create(
            model=model, instructions=system, input=user,
            tools=[{"type": "web_search_preview"}],
        )
        return resp.output_text
    except Exception:
        print("  ⚠ Responses API unavailable, falling back (no live search)", file=sys.stderr)
        resp = client.chat.completions.create(
            model=model,
            response_format={"type": "json_object"},
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user}],
        )
        return resp.choices[0].message.content


def call_copilot(system: str, user: str, api_key: str) -> str:
    try:
        from openai import AzureOpenAI  # type: ignore
    except ImportError:
        raise RuntimeError("pip install openai")
    endpoint = os.getenv("COPILOT_ENDPOINT", "")
    client = AzureOpenAI(api_key=api_key, azure_endpoint=endpoint,
                         api_version="2024-05-01-preview")
    resp = client.chat.completions.create(
        model=os.getenv("COPILOT_DEPLOYMENT", "gpt-4o"),
        response_format={"type": "json_object"},
        messages=[{"role": "system", "content": system},
                  {"role": "user", "content": user}],
    )
    return resp.choices[0].message.content


CALLERS = {
    "claude":  call_claude,
    "gemini":  call_gemini,
    "chatgpt": call_chatgpt,
    "copilot": call_copilot,
}

# ---------------------------------------------------------------------------
# PARSING
# ---------------------------------------------------------------------------

def parse_response(raw: str) -> dict:
    raw = re.sub(r"```json\s*", "", raw)
    raw = re.sub(r"```\s*", "", raw)
    try:
        return json.loads(raw.strip())
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{[\s\S]*\}", raw)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            pass
    raise ValueError(f"Could not parse JSON from AI response.\nFirst 500 chars:\n{raw[:500]}")


# ---------------------------------------------------------------------------
# VALIDATION
# ---------------------------------------------------------------------------

VALID_TAGS = {
    "earnings_week", "fomc_week", "cpi_week", "nfp_week",
    "war_escalation", "trade_war", "geopolitical_calm",
    "risk_on", "risk_off", "low_liquidity", "tech_leading",
    "value_rotation", "small_cap_strength", "holiday_thinned",
    "summer_doldrums", "expiry_friday",
}
VALID_BIAS = {"risk_on", "risk_off", "neutral", "bullish", "bearish"}


def validate_weekly(raw: dict) -> dict:
    now = datetime.now(ET)
    monday = (now - timedelta(days=now.weekday())).strftime("%Y-%m-%d")
    return {
        "date":                   now.strftime("%Y-%m-%d"),
        "week_of":                raw.get("week_of", monday),
        "earnings_week_full":     raw.get("earnings_week_full", {}),
        "high_impact_earnings":   [str(t).upper() for t in raw.get("high_impact_earnings", [])],
        "fomc_dates_this_month":  raw.get("fomc_dates_this_month", {}),
        "fed_speakers":           raw.get("fed_speakers", []),
        "economic_calendar_week": raw.get("economic_calendar_week", []),
        "sector_themes_week":     raw.get("sector_themes_week", {}),
        "rotation_thesis":        raw.get("rotation_thesis", ""),
        "geopolitical_themes":    raw.get("geopolitical_themes", []),
        "macro_risks":            raw.get("macro_risks", []),
        "key_structural_levels":  raw.get("key_structural_levels", {}),
        "chart_patterns":         raw.get("chart_patterns", []),
        "sources":                raw.get("sources", []),
        "fetched_at":             now.isoformat(),
        "fetched_by":             raw.get("_provider", "unknown"),
    }


def validate_daily(raw: dict) -> dict:
    now = datetime.now(ET)
    raw_tags = raw.get("tags", [])
    if isinstance(raw_tags, str):
        raw_tags = [raw_tags]
    mb_raw = str(raw.get("macro_bias", raw.get("sentiment", "neutral"))).lower()
    mb = mb_raw if mb_raw in VALID_BIAS else "neutral"
    return {
        "date":                   now.strftime("%Y-%m-%d"),
        "time_generated":         now.strftime("%H:%M:%S"),
        "macro_bias":             mb,
        "tags":                   [t for t in raw_tags if t in VALID_TAGS],
        "earnings_today":         [str(t).upper() for t in raw.get("earnings_today", [])],
        "earnings_after_close":   [str(t).upper() for t in raw.get("earnings_after_close", [])],
        "events":                 raw.get("today_economic_events", raw.get("events", [])),
        "geopolitical":           raw.get("geopolitical", []),
        "sector_themes":          raw.get("sector_momentum", raw.get("sector_themes", {})),
        "vix":                    raw.get("vix", {}),
        "premarket":              raw.get("premarket", {}),
        "key_levels_today":       raw.get("key_levels_today", {}),
        "today_earnings_reports": raw.get("today_earnings_reports", {}),
        "setup_ideas":            raw.get("setup_ideas", []),
        "risk_warnings":          raw.get("risk_warnings", []),
        "notes":                  raw.get("notes", ""),
        "custom_narrative_applied": bool(raw.get("custom_narrative_applied", False)),
        "sources":                raw.get("sources", []),
        "fetched_at":             now.isoformat(),
        "fetched_by":             raw.get("_provider", "unknown"),
        "available_tags_reference": sorted(VALID_TAGS),
    }


# ---------------------------------------------------------------------------
# MERGE
# ---------------------------------------------------------------------------

def merge_contexts(daily: dict) -> dict:
    """Merge daily + weekly into daily_context_merged.json. Daily values win."""
    if not WEEKLY_OUT.exists():
        return {**daily, "_merge_note": "weekly_context.json missing — run --weekly first"}
    with open(WEEKLY_OUT) as f:
        weekly = json.load(f)

    merged = {**weekly, **daily}   # daily wins on key conflicts

    # Back-fill daily earnings from weekly calendar
    day_name = datetime.now(ET).strftime("%A").lower()
    week_cal = weekly.get("earnings_week_full", {})
    if not merged.get("earnings_today") and day_name in week_cal:
        merged["earnings_today"] = week_cal[day_name]
    if not merged.get("earnings_after_close"):
        merged["earnings_after_close"] = week_cal.get("after_close", [])

    # Derive tags from weekly data
    tags = set(daily.get("tags", []))
    if weekly.get("fomc_dates_this_month", {}).get("meeting_dates"):
        tags.add("fomc_week")
    if week_cal:
        tags.add("earnings_week")
    merged["tags"] = sorted(tags)
    merged["merged_at"] = datetime.now(ET).isoformat()
    merged["weekly_context_date"] = weekly.get("date", "unknown")
    return merged


# ---------------------------------------------------------------------------
# LOGGING
# ---------------------------------------------------------------------------

def write_log(mode: str, provider: str, raw: str, parsed: dict) -> None:
    today = datetime.now(ET).strftime("%Y-%m-%d")
    log_dir = LOGS_WEEKLY if mode == "weekly" else LOGS_DAILY
    path = log_dir / f"news_{today}_{provider}.log"
    with open(path, "w") as f:
        f.write(f"=== ICT News Fetch Log ===\n")
        f.write(f"Mode: {mode}\nDate: {today}\nProvider: {provider}\n\n")
        f.write("--- RAW AI RESPONSE ---\n")
        f.write(raw)
        f.write("\n\n--- PARSED & VALIDATED ---\n")
        f.write(json.dumps(parsed, indent=2))
    print(f"  Log → {path}")


# ---------------------------------------------------------------------------
# MODE RUNNERS (importable for testing)
# ---------------------------------------------------------------------------

def run_weekly(provider: str, dry_run: bool = False,
               show_output: bool = False) -> Optional[dict]:
    print(f"\n{'='*68}\n  WEEKLY FETCH   provider={provider}\n{'='*68}")
    prompt_cfg = load_prompt_file(PROMPT_WEEKLY)
    system, user = build_prompt(prompt_cfg)
    print(f"  System: {len(system)} chars   User: {len(user)} chars")

    if dry_run:
        print(f"\n{'─'*68}\n  DRY RUN — showing prompt only\n{'─'*68}")
        print("--- SYSTEM ---"); print(system)
        print("--- USER (first 2000) ---"); print(user[:2000])
        return None

    api_key = _resolve_api_key(provider)
    if not api_key:
        _die_no_key(provider)

    print(f"\n  Calling {provider}...")
    raw = CALLERS[provider](system, user, api_key)
    print(f"  ✓ {len(raw)} chars received")

    ai_out = parse_response(raw)
    ai_out["_provider"] = provider
    result = validate_weekly(ai_out)

    WEEKLY_OUT.write_text(json.dumps(result, indent=2))
    print(f"  ✓ Written → {WEEKLY_OUT.name}")
    write_log("weekly", provider, raw, result)

    if show_output:
        print(json.dumps(result, indent=2))
    return result


def run_daily(provider: str, dry_run: bool = False,
              show_output: bool = False) -> Optional[dict]:
    print(f"\n{'='*68}\n  DAILY FETCH   provider={provider}\n{'='*68}")
    prompt_cfg = load_prompt_file(PROMPT_DAILY)
    narrative  = load_narrative()
    print(f"  Narrative: {'%d chars' % len(narrative) if narrative else 'none'}")
    system, user = build_prompt(prompt_cfg, narrative)
    print(f"  System: {len(system)} chars   User: {len(user)} chars")

    if dry_run:
        print(f"\n{'─'*68}\n  DRY RUN — showing prompt only\n{'─'*68}")
        print("--- SYSTEM ---"); print(system)
        print("--- USER (first 2000) ---"); print(user[:2000])
        return None

    api_key = _resolve_api_key(provider)
    if not api_key:
        _die_no_key(provider)

    print(f"\n  Calling {provider}...")
    raw = CALLERS[provider](system, user, api_key)
    print(f"  ✓ {len(raw)} chars received")

    ai_out = parse_response(raw)
    ai_out["_provider"] = provider
    daily = validate_daily(ai_out)

    DAILY_OUT.write_text(json.dumps(daily, indent=2))
    print(f"  ✓ Daily  → {DAILY_OUT.name}")

    merged = merge_contexts(daily)
    MERGED_OUT.write_text(json.dumps(merged, indent=2))
    print(f"  ✓ Merged → {MERGED_OUT.name}")

    write_log("daily", provider, raw, daily)

    pm = daily.get("premarket", {})
    print(f"\n  macro_bias={daily.get('macro_bias')}  tags={daily.get('tags')}")
    if pm:
        print(f"  premarket: NQ={pm.get('NQ_pct_change')} ES={pm.get('ES_pct_change')} YM={pm.get('YM_pct_change')}")

    if show_output:
        print(json.dumps(merged, indent=2))
    return daily


def _die_no_key(provider: str) -> None:
    env = dict(claude="ANTHROPIC_API_KEY", gemini="GOOGLE_API_KEY",
               chatgpt="OPENAI_API_KEY", copilot="COPILOT_API_KEY")
    print(f"\n  ✗ No API key for '{provider}'.")
    print(f"    Set it with:  export {env.get(provider, 'YOUR_API_KEY')}=...")
    print(f"    Or create ~/.ict_keys with: {env.get(provider,'key').lower()}=...")
    sys.exit(1)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Fetch market context via AI into weekly/daily JSON files.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--weekly", action="store_true",
                      help="Weekly fetch (earnings, FOMC, sector themes). Run Mondays.")
    mode.add_argument("--daily", action="store_true",
                      help="Daily fetch (premarket, VIX, sentiment). Run every weekday.")
    parser.add_argument("--provider", default=_preferred_provider(),
                        choices=list(CALLERS),
                        help="AI provider (default: from ict_config.yaml or PREFERRED_PROVIDER)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print prompt without calling the AI")
    parser.add_argument("--show-output", action="store_true",
                        help="Pretty-print the output JSON after writing")
    args = parser.parse_args()

    if args.weekly:
        run_weekly(args.provider, args.dry_run, args.show_output)
    else:
        run_daily(args.provider, args.dry_run, args.show_output)


if __name__ == "__main__":
    main()
