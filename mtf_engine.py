"""
mtf_engine.py
=============
Multi-timeframe wrapper around ICTEngine.

Three things live here:
  - MTFData                 → holds candles for one instrument across N timeframes
  - MultiTimeframeAnalysis  → runs ICTEngine on each TF and exposes bias + alignment
  - SetupRunner             → loads plugin setups from ./setups/ and runs them all

Lower timeframe (LTF) entries should align with higher timeframe (HTF) bias.
That's the whole point of MTF: a 5m FVG that fights the 1h trend is a worse trade
than the same FVG that confirms it.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from ict_engine import (Candle, ICTEngine, TradingSignal,
                        VolumeProfile, EconomicCalendar)


# =====================================================================
# Timeframe helpers
# =====================================================================

# minutes per bar for each TF name
TF_MINUTES = {
    "1m": 1, "5m": 5, "15m": 15, "30m": 30,
    "1h": 60, "4h": 240, "daily": 1440,
}

# higher TFs (used for "is this aligned" checks)
HIGHER_TFS = {
    "1m":   ["5m", "15m", "1h", "4h", "daily"],
    "5m":   ["15m", "1h", "4h", "daily"],
    "15m":  ["1h", "4h", "daily"],
    "1h":   ["4h", "daily"],
    "4h":   ["daily"],
    "daily": [],
}


def aggregate_candles(source: List[Candle], target_minutes: int,
                      source_minutes: int = 5) -> List[Candle]:
    """Combine N source candles into 1 target-TF candle. Drops partial buckets."""
    if target_minutes <= source_minutes:
        return source
    bucket = target_minutes // source_minutes
    out: List[Candle] = []
    for i in range(0, len(source) - bucket + 1, bucket):
        batch = source[i:i + bucket]
        out.append(Candle(
            timestamp=batch[0].timestamp,
            open=batch[0].open,
            high=max(c.high for c in batch),
            low=min(c.low for c in batch),
            close=batch[-1].close,
            volume=sum(c.volume for c in batch),
        ))
    return out


# =====================================================================
# MTFData — multi-timeframe container for one instrument
# =====================================================================

@dataclass
class MTFData:
    """
    Holds candles at multiple timeframes for one instrument.
    Build it from a single 5m feed and let it aggregate, OR pass each TF separately.
    """
    instrument: str
    timeframes: Dict[str, List[Candle]] = field(default_factory=dict)

    @classmethod
    def from_5m(cls, instrument: str, candles_5m: List[Candle],
                build: List[str] = ("5m", "15m", "1h", "4h")) -> "MTFData":
        d = cls(instrument=instrument)
        for tf in build:
            mins = TF_MINUTES[tf]
            d.timeframes[tf] = aggregate_candles(candles_5m, mins, 5)
        return d

    def add(self, tf: str, candles: List[Candle]) -> None:
        self.timeframes[tf] = candles

    def get(self, tf: str) -> List[Candle]:
        return self.timeframes.get(tf, [])

    def available(self) -> List[str]:
        return list(self.timeframes.keys())


# =====================================================================
# MultiTimeframeAnalysis — bias + structure across TFs
# =====================================================================

class MultiTimeframeAnalysis:
    """
    Runs ICTEngine on each available timeframe and exposes:
      - structure per TF
      - order blocks per TF
      - FVGs per TF
      - alignment score (how many higher TFs confirm a direction)
    """

    def __init__(self, mtf_data: MTFData, config: Dict):
        self.mtf_data = mtf_data
        self.config = config
        self.per_tf: Dict[str, Dict] = {}
        self._analyze()

    def _analyze(self) -> None:
        # min bars per TF — higher TFs need fewer bars to show structure
        min_bars = {"5m": 50, "15m": 40, "30m": 30,
                    "1h": 25, "4h": 15, "daily": 10}
        for tf, candles in self.mtf_data.timeframes.items():
            if len(candles) < min_bars.get(tf, 30):
                continue
            engine = ICTEngine(self.config)
            engine.load(candles)
            engine.detect_order_blocks()
            engine.detect_fvgs()
            self.per_tf[tf] = {
                "engine": engine,
                "structure": engine.market_structure(),
                "order_blocks": engine.order_blocks,
                "fvgs": engine.fvgs,
                "last_close": candles[-1].close,
                "last_ts": candles[-1].timestamp,
            }

    def structure(self, tf: str) -> str:
        return self.per_tf.get(tf, {}).get("structure", "neutral")

    def engine_for(self, tf: str) -> Optional[ICTEngine]:
        return self.per_tf.get(tf, {}).get("engine")

    def alignment_score(self, ltf: str, direction: str) -> Dict:
        """
        How many higher TFs confirm `direction`?
        Returns {'agreed': N, 'total': M, 'pct': float, 'breakdown': {...}}
        """
        higher = [tf for tf in HIGHER_TFS.get(ltf, []) if tf in self.per_tf]
        breakdown = {}
        agreed = 0
        for tf in higher:
            s = self.per_tf[tf]["structure"]
            confirms = (direction == "LONG" and s == "bullish") or \
                       (direction == "SHORT" and s == "bearish")
            breakdown[tf] = {"structure": s, "confirms": confirms}
            if confirms:
                agreed += 1
        total = len(higher)
        return {
            "agreed": agreed,
            "total": total,
            "pct": (agreed / total * 100) if total else 0,
            "breakdown": breakdown,
        }

    def htf_levels_near(self, tf: str, price: float,
                        atr_distance: float) -> Dict:
        """Find HTF order blocks / FVGs within `atr_distance` of `price`."""
        info = self.per_tf.get(tf, {})
        nearby_obs = [ob for ob in info.get("order_blocks", [])
                      if abs(price - (ob.level_high + ob.level_low) / 2)
                      < atr_distance]
        nearby_fvgs = [f for f in info.get("fvgs", [])
                       if f.mitigation != "full"
                       and abs(price - (f.top + f.bottom) / 2) < atr_distance]
        return {"order_blocks": nearby_obs, "fvgs": nearby_fvgs}

    def summary(self) -> Dict:
        """One-glance multi-TF status."""
        return {tf: {
            "structure": info["structure"],
            "order_blocks": len(info.get("order_blocks", [])),
            "fvgs": len([f for f in info.get("fvgs", [])
                        if f.mitigation != "full"]),
            "last_close": info["last_close"],
        } for tf, info in self.per_tf.items()}


# =====================================================================
# SetupRunner — loads plugin setups and runs them
# =====================================================================

class SetupRunner:
    """
    Auto-discovers all setups in ./setups/ and runs eligible ones against the
    current market state. The whole point of v3: new setups drop in as files,
    no engine code changes.
    """

    def __init__(self, config: Dict, context=None):
        self.config = config
        self.context = context
        # late import so users without setups/ folder can still use ict_engine.py
        from setups import discover_setups
        self.setup_classes = discover_setups()
        self.setups = [cls() for cls in self.setup_classes]

    def list_setups(self) -> List[Dict]:
        """For inspection / debugging."""
        return [{
            "name": s.name,
            "direction": s.direction,
            "ltf": s.timeframe,
            "htf": s.htf_required,
            "instruments": s.metadata.get("preferred_instruments", []),
            "windows": s.metadata.get("time_windows", []),
        } for s in self.setups]

    def run(self,
            mtf_by_instrument: Dict[str, MTFData],
            primary_instrument: str,
            correlation=None) -> List[TradingSignal]:
        primary_mtf = mtf_by_instrument.get(primary_instrument)
        if not primary_mtf:
            return []

        mtf_analysis = MultiTimeframeAnalysis(primary_mtf, self.config)

        # Determine current session window from the LTF data
        ltf_candles = primary_mtf.get("5m") or \
                      primary_mtf.get(primary_mtf.available()[0])
        if not ltf_candles:
            return []
        last_ts = ltf_candles[-1].timestamp

        vp = VolumeProfile(self.config)
        cal = EconomicCalendar(self.config)
        current_window = vp.get_window(last_ts).get("name", "unknown")
        in_blackout, blackout_event = cal.is_in_blackout(last_ts)

        signals: List[TradingSignal] = []
        for setup in self.setups:
            try:
                if not setup.is_eligible(self.context, current_window,
                                         primary_instrument, in_blackout):
                    continue
                signal = setup.detect(mtf_analysis, correlation,
                                      self.context, primary_instrument)
                if signal:
                    # Always tag the signal with its setup metadata so the AI
                    # validator sees the human's reasoning, not just levels.
                    signal.notes.append(f"setup={setup.name}")
                    if setup.metadata.get("thesis"):
                        signal.notes.append(f"thesis={setup.metadata['thesis']}")
                    signals.append(signal)
            except Exception as e:
                # one bad setup shouldn't kill the run
                print(f"  ⚠ setup '{setup.name}' raised: {e}")

        signals.sort(key=lambda s: s.confidence, reverse=True)
        return signals
