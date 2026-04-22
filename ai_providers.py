"""
ai_providers.py
===============
One clean interface for four AI providers:

    provider = get_provider("claude")     # or "gemini", "chatgpt", "copilot"
    response = provider.analyze(signal)

Also supports consensus mode — query several AIs and check agreement:

    consensus = ConsensusAnalyzer(["claude", "gemini", "chatgpt"])
    verdict = consensus.analyze(signal)

All providers return the same `AIVerdict` shape so the rest of the system
doesn't care which AI answered.
"""

from __future__ import annotations
import os
import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, asdict
from typing import Dict, List, Optional


SYSTEM_PROMPT = """You are a professional futures trading advisor specialized in
ICT (Inner Circle Trader) methodology applied to CME index futures (NQ, ES, YM).

Your job: given an ICT trading signal, return a structured verdict.

Respond ONLY with a single JSON object, no prose. Schema:
{
  "verdict": "TAKE" | "WAIT" | "SKIP",
  "win_probability": <integer 0-100>,
  "primary_reason": "<one short sentence>",
  "concerns": ["<concern 1>", "<concern 2>"],
  "recommended_size_pct": <integer 0-100>,
  "preferred_target": "1:1" | "2:1" | "3:1" | "5:1"
}

Decision rubric:
- TAKE: confidence ≥ 80, in active volume window, no news blackout, setup aligns
  with higher-timeframe trend.
- WAIT: setup is valid but needs confirmation (retest, rejection candle, volume).
- SKIP: low confidence, in news blackout, low-volume window, or counter-trend.
"""


@dataclass
class AIVerdict:
    provider: str
    verdict: str           # TAKE | WAIT | SKIP
    win_probability: int
    primary_reason: str
    concerns: List[str]
    recommended_size_pct: int
    preferred_target: str
    raw_response: str = ""

    def to_dict(self) -> Dict:
        return asdict(self)


# =====================================================================
# Prompt builder
# =====================================================================

def build_user_prompt(signal: Dict, market_context: Optional[Dict] = None) -> str:
    """Format a signal dict (from TradingSignal.to_dict()) into a prompt."""
    ctx = market_context or {}
    return f"""Analyze this ICT trading signal and return your JSON verdict.

SIGNAL
------
Instrument: {signal.get('instrument')}
Direction: {signal.get('direction')}
Setup: {signal.get('setup_type')}
Timestamp: {signal.get('timestamp')}
Confidence Score: {signal.get('confidence')}/100

ENTRY / EXIT
------------
Entry: {signal.get('entry')}
Stop:  {signal.get('stop')}
Risk:  {signal.get('risk_points')} points
Targets: {json.dumps(signal.get('targets', []))}

CONTEXT
-------
Session Window: {signal.get('session_window')}
In News Blackout: {signal.get('in_news_blackout')}
Next Event: {signal.get('near_news_event') or 'none within 4h'}
Relative Volume: {signal.get('relative_volume')}x average
Scoring Notes: {signal.get('notes')}

ADDITIONAL CONTEXT
------------------
{json.dumps(ctx, indent=2) if ctx else '(none provided)'}

Return JSON only.
"""


def parse_verdict(raw: str, provider: str) -> AIVerdict:
    """Robustly extract JSON from model output (some wrap it in ```json)."""
    match = re.search(r"\{[\s\S]*\}", raw)
    blob = match.group(0) if match else raw
    try:
        data = json.loads(blob)
    except json.JSONDecodeError:
        # Fallback verdict if model misformats
        return AIVerdict(
            provider=provider,
            verdict="WAIT",
            win_probability=50,
            primary_reason="AI response could not be parsed",
            concerns=["parse error"],
            recommended_size_pct=0,
            preferred_target="2:1",
            raw_response=raw
        )
    return AIVerdict(
        provider=provider,
        verdict=data.get("verdict", "WAIT").upper(),
        win_probability=int(data.get("win_probability", 50)),
        primary_reason=data.get("primary_reason", ""),
        concerns=data.get("concerns", []),
        recommended_size_pct=int(data.get("recommended_size_pct", 0)),
        preferred_target=data.get("preferred_target", "2:1"),
        raw_response=raw
    )


# =====================================================================
# Base class
# =====================================================================

class AIProvider(ABC):
    name: str = ""

    @abstractmethod
    def _call(self, system: str, user: str) -> str:
        """Return the model's raw text."""
        pass

    def analyze(self, signal: Dict,
                market_context: Optional[Dict] = None) -> AIVerdict:
        user = build_user_prompt(signal, market_context)
        raw = self._call(SYSTEM_PROMPT, user)
        return parse_verdict(raw, self.name)


# =====================================================================
# Claude (Anthropic)
# =====================================================================

class ClaudeProvider(AIProvider):
    name = "claude"

    def __init__(self, model: str = "claude-opus-4-7",
                 api_key: Optional[str] = None):
        self.model = model
        self.api_key = api_key or os.getenv("ANTHROPIC_API_KEY")

    def _call(self, system: str, user: str) -> str:
        try:
            from anthropic import Anthropic
        except ImportError:
            raise RuntimeError("pip install anthropic")
        client = Anthropic(api_key=self.api_key)
        msg = client.messages.create(
            model=self.model,
            max_tokens=1500,
            system=system,
            messages=[{"role": "user", "content": user}]
        )
        return msg.content[0].text


# =====================================================================
# Gemini (Google)
# =====================================================================

class GeminiProvider(AIProvider):
    name = "gemini"

    def __init__(self, model: str = "gemini-2.0-flash-exp",
                 api_key: Optional[str] = None):
        self.model = model
        self.api_key = api_key or os.getenv("GOOGLE_API_KEY")

    def _call(self, system: str, user: str) -> str:
        try:
            import google.generativeai as genai
        except ImportError:
            raise RuntimeError("pip install google-generativeai")
        genai.configure(api_key=self.api_key)
        model = genai.GenerativeModel(
            model_name=self.model,
            system_instruction=system
        )
        resp = model.generate_content(user)
        return resp.text


# =====================================================================
# ChatGPT (OpenAI)
# =====================================================================

class ChatGPTProvider(AIProvider):
    name = "chatgpt"

    def __init__(self, model: str = "gpt-4o",
                 api_key: Optional[str] = None):
        self.model = model
        self.api_key = api_key or os.getenv("OPENAI_API_KEY")

    def _call(self, system: str, user: str) -> str:
        try:
            from openai import OpenAI
        except ImportError:
            raise RuntimeError("pip install openai")
        client = OpenAI(api_key=self.api_key)
        resp = client.chat.completions.create(
            model=self.model,
            max_tokens=1500,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user}
            ]
        )
        return resp.choices[0].message.content


# =====================================================================
# Copilot (GitHub or Microsoft/Azure OpenAI)
# =====================================================================

class CopilotProvider(AIProvider):
    """
    Copilot is accessible two ways:
      1. GitHub Copilot Chat API (for Copilot Business/Enterprise subscribers)
      2. Microsoft Copilot via Azure OpenAI Service (recommended for apps)

    This class defaults to the Azure OpenAI path because it's the stable
    programmatic option. Set COPILOT_API_KEY and COPILOT_ENDPOINT.
    """
    name = "copilot"

    def __init__(self, model: str = "gpt-4o",
                 api_key: Optional[str] = None,
                 endpoint: Optional[str] = None,
                 deployment: Optional[str] = None):
        self.model = model
        self.api_key = api_key or os.getenv("COPILOT_API_KEY")
        self.endpoint = endpoint or os.getenv("COPILOT_ENDPOINT")
        self.deployment = deployment or os.getenv("COPILOT_DEPLOYMENT", model)

    def _call(self, system: str, user: str) -> str:
        try:
            from openai import AzureOpenAI
        except ImportError:
            raise RuntimeError("pip install openai")
        client = AzureOpenAI(
            api_key=self.api_key,
            azure_endpoint=self.endpoint,
            api_version="2024-02-15-preview"
        )
        resp = client.chat.completions.create(
            model=self.deployment,
            max_tokens=1500,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user}
            ]
        )
        return resp.choices[0].message.content


# =====================================================================
# Factory
# =====================================================================

_PROVIDERS = {
    "claude": ClaudeProvider,
    "gemini": GeminiProvider,
    "chatgpt": ChatGPTProvider,
    "copilot": CopilotProvider,
}


def get_provider(name: str, **kwargs) -> AIProvider:
    """`get_provider('claude')` or `get_provider('gemini', model='gemini-1.5-pro')`."""
    name = name.lower()
    if name not in _PROVIDERS:
        raise ValueError(f"Unknown provider '{name}'. Options: {list(_PROVIDERS)}")
    return _PROVIDERS[name](**kwargs)


# =====================================================================
# Consensus mode
# =====================================================================

class ConsensusAnalyzer:
    """
    Queries multiple providers and reports agreement.

        c = ConsensusAnalyzer(["claude", "gemini", "chatgpt"])
        result = c.analyze(signal)
        result['decision']   # 'TAKE' / 'WAIT' / 'SKIP'
        result['agreement']  # '2_of_3' / '3_of_3' etc.
    """

    def __init__(self, providers: List[str]):
        self.providers = [get_provider(p) for p in providers]

    def analyze(self, signal: Dict,
                market_context: Optional[Dict] = None) -> Dict:
        verdicts: List[AIVerdict] = []
        for p in self.providers:
            try:
                verdicts.append(p.analyze(signal, market_context))
            except Exception as e:
                verdicts.append(AIVerdict(
                    provider=p.name,
                    verdict="SKIP",
                    win_probability=0,
                    primary_reason=f"provider error: {e}",
                    concerns=[str(e)],
                    recommended_size_pct=0,
                    preferred_target="2:1"
                ))

        counts = {"TAKE": 0, "WAIT": 0, "SKIP": 0}
        for v in verdicts:
            counts[v.verdict] = counts.get(v.verdict, 0) + 1

        # majority decision
        decision = max(counts, key=counts.get)
        agreement = f"{counts[decision]}_of_{len(verdicts)}"
        avg_prob = (sum(v.win_probability for v in verdicts) / len(verdicts)
                    if verdicts else 0)

        return {
            "decision": decision,
            "agreement": agreement,
            "avg_win_probability": round(avg_prob, 1),
            "individual_verdicts": [v.to_dict() for v in verdicts]
        }
