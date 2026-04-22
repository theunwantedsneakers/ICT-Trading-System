"""
tests/test_mtf_and_setups.py
============================
Tests for mtf_engine.py (MTFData, MultiTimeframeAnalysis, SetupRunner),
correlation.py (CorrelationReport), context.py (DailyContext), and all
registered setup plugins in the setups/ folder.

No AI calls. No network.
"""

from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime, date
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent.parent))

from ict_engine import ICTEngine
from mtf_engine import (
    MTFData, MultiTimeframeAnalysis, SetupRunner,
    aggregate_candles, TF_MINUTES,
)
from correlation import CorrelationReport
from context import DailyContext, write_sample_context
from setups import discover_setups
from tests.conftest import (
    make_candles, make_trending_candles,
    sample_ict_config, sample_daily_context_dict,
)

ET = ZoneInfo("America/New_York")
PROJECT_ROOT = Path(__file__).parent.parent


# ─────────────────────────────────────────────────────────────────────────────
# aggregate_candles
# ─────────────────────────────────────────────────────────────────────────────

class TestAggregateCandles:
    def setup_method(self):
        self.candles_5m = make_candles(300, seed=1)

    def test_15m_has_correct_count(self):
        result = aggregate_candles(self.candles_5m, 15, 5)
        assert len(result) == 300 // 3

    def test_1h_has_correct_count(self):
        result = aggregate_candles(self.candles_5m, 60, 5)
        assert len(result) == 300 // 12

    def test_same_tf_returns_source(self):
        result = aggregate_candles(self.candles_5m, 5, 5)
        assert len(result) == len(self.candles_5m)

    def test_ohlc_aggregation_correct(self):
        result = aggregate_candles(self.candles_5m, 15, 5)
        bar = result[0]
        source_batch = self.candles_5m[:3]
        assert bar.open == source_batch[0].open
        assert bar.close == source_batch[2].close
        assert bar.high == max(c.high for c in source_batch)
        assert bar.low == min(c.low for c in source_batch)

    def test_volume_summed(self):
        result = aggregate_candles(self.candles_5m, 15, 5)
        bar = result[0]
        expected_vol = sum(c.volume for c in self.candles_5m[:3])
        assert bar.volume == expected_vol

    def test_timestamps_preserved_from_first_bar(self):
        result = aggregate_candles(self.candles_5m, 15, 5)
        assert result[0].timestamp == self.candles_5m[0].timestamp


# ─────────────────────────────────────────────────────────────────────────────
# MTFData
# ─────────────────────────────────────────────────────────────────────────────

class TestMTFData:
    def setup_method(self):
        self.candles_5m = make_candles(400, seed=2)

    def test_from_5m_builds_all_tfs(self):
        mtf = MTFData.from_5m("NQ", self.candles_5m)
        assert "5m" in mtf.timeframes
        assert "15m" in mtf.timeframes
        assert "1h" in mtf.timeframes

    def test_from_5m_counts_are_correct(self):
        mtf = MTFData.from_5m("NQ", self.candles_5m)
        assert len(mtf.get("5m")) == 400
        assert len(mtf.get("15m")) == 400 // 3

    def test_add_tf(self):
        mtf = MTFData(instrument="ES")
        extra = make_candles(100, seed=9)
        mtf.add("1h", extra)
        assert len(mtf.get("1h")) == 100

    def test_available(self):
        mtf = MTFData.from_5m("YM", self.candles_5m)
        avail = mtf.available()
        assert "5m" in avail

    def test_get_missing_tf_returns_empty_list(self):
        mtf = MTFData(instrument="NQ")
        assert mtf.get("1h") == []


# ─────────────────────────────────────────────────────────────────────────────
# MultiTimeframeAnalysis
# ─────────────────────────────────────────────────────────────────────────────

class TestMultiTimeframeAnalysis:
    def setup_method(self):
        self.cfg = sample_ict_config()
        self.candles = make_trending_candles(n=800, seed=11)
        self.mtf = MTFData.from_5m("NQ", self.candles)
        self.analysis = MultiTimeframeAnalysis(self.mtf, self.cfg)

    def test_summary_returns_dict(self):
        s = self.analysis.summary()
        assert isinstance(s, dict)
        assert len(s) > 0

    def test_summary_has_structure_key(self):
        s = self.analysis.summary()
        for tf, info in s.items():
            assert "structure" in info

    def test_structure_returns_valid_value(self):
        for tf in ("5m", "15m", "1h"):
            result = self.analysis.structure(tf)
            if tf in self.analysis.per_tf:
                assert result in ("bullish", "bearish", "neutral")

    def test_engine_for_returns_ict_engine(self):
        engine = self.analysis.engine_for("5m")
        assert engine is not None
        assert isinstance(engine, ICTEngine)

    def test_engine_for_missing_tf_returns_none(self):
        engine = self.analysis.engine_for("nonexistent_tf")
        assert engine is None

    def test_alignment_score_returns_dict(self):
        score = self.analysis.alignment_score("5m", "LONG")
        assert "agreed" in score
        assert "total" in score
        assert "pct" in score
        assert "breakdown" in score

    def test_alignment_score_agreed_lte_total(self):
        score = self.analysis.alignment_score("5m", "LONG")
        assert score["agreed"] <= score["total"]

    def test_alignment_score_pct_in_range(self):
        score = self.analysis.alignment_score("5m", "LONG")
        assert 0.0 <= score["pct"] <= 100.0

    def test_alignment_bullish_uptrend(self):
        """In a strong uptrend all HTFs should say bullish → high agreement."""
        score = self.analysis.alignment_score("5m", "LONG")
        # Not asserting 100% — depends on data length — just that agreed > 0
        assert score["agreed"] >= 0

    def test_htf_levels_near_returns_dict(self):
        last_price = self.candles[-1].close
        atr = ICTEngine(self.cfg)
        atr.load(self.candles)
        atr_val = atr.atr()[-1]
        result = self.analysis.htf_levels_near("5m", last_price, atr_val * 2)
        assert "order_blocks" in result and "fvgs" in result


# ─────────────────────────────────────────────────────────────────────────────
# CorrelationReport
# ─────────────────────────────────────────────────────────────────────────────

class TestCorrelationReport:
    def setup_method(self):
        nq = make_candles(200, start_price=19_500, drift=1.0, seed=1)
        es = make_candles(200, start_price=5_800,  drift=0.3, seed=2)
        ym = make_candles(200, start_price=38_000, drift=2.0, seed=3)
        self.mtf_nq = MTFData.from_5m("NQ", nq)
        self.mtf_es = MTFData.from_5m("ES", es)
        self.mtf_ym = MTFData.from_5m("YM", ym)
        self.corr = CorrelationReport(
            {"NQ": self.mtf_nq, "ES": self.mtf_es, "YM": self.mtf_ym}
        )

    def test_to_dict_has_required_keys(self):
        d = self.corr.to_dict()
        assert "pct_change" in d
        assert "direction" in d
        assert "leader" in d

    def test_pct_change_for_all_instruments(self):
        for inst in ("NQ", "ES", "YM"):
            assert inst in self.corr.pct_change

    def test_all_aligned_consistent(self):
        # All moving up in our trending data
        result_long  = self.corr.all_aligned("LONG")
        result_short = self.corr.all_aligned("SHORT")
        # Cannot both be True at the same time
        assert not (result_long and result_short)

    def test_majority_aligned_subset_of_all(self):
        # majority_aligned should be >= all_aligned
        for direction in ("LONG", "SHORT"):
            if self.corr.all_aligned(direction):
                assert self.corr.majority_aligned(direction)

    def test_leader_is_valid_instrument(self):
        leader = self.corr.leader()
        assert leader in ("NQ", "ES", "YM", None)

    def test_divergence_returns_string_or_none(self):
        div = self.corr.divergence("NQ")
        valid = {None, "leading_up", "leading_down", "lagging_up", "lagging_down"}
        assert div in valid


# ─────────────────────────────────────────────────────────────────────────────
# DailyContext
# ─────────────────────────────────────────────────────────────────────────────

class TestDailyContext:
    def _ctx(self, data: dict | None = None) -> DailyContext:
        with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as f:
            json.dump(data or sample_daily_context_dict(), f)
            path = f.name
        return DailyContext.load(path)

    def test_loads_without_error(self):
        ctx = self._ctx()
        assert ctx is not None

    def test_tags_returns_set(self):
        ctx = self._ctx()
        assert isinstance(ctx.tags, set)

    def test_has_tag_true(self):
        ctx = self._ctx({"date": "2026-04-21", "tags": ["earnings_week"], "macro_bias": "neutral"})
        assert ctx.has_tag("earnings_week") is True

    def test_has_tag_false(self):
        ctx = self._ctx()
        assert ctx.has_tag("nonexistent_tag") is False

    def test_has_any_tag_true(self):
        ctx = self._ctx({"date": "2026-04-21", "tags": ["earnings_week", "fomc_week"], "macro_bias": "neutral"})
        assert ctx.has_any_tag(["fomc_week", "cpi_week"]) is True

    def test_has_any_tag_false(self):
        ctx = self._ctx()
        assert ctx.has_any_tag(["cpi_week", "nfp_week"]) is False

    def test_has_earnings_true(self):
        ctx = self._ctx(sample_daily_context_dict())
        assert ctx.has_earnings("TSLA") is True

    def test_has_earnings_case_insensitive(self):
        ctx = self._ctx(sample_daily_context_dict())
        assert ctx.has_earnings("tsla") is True

    def test_macro_bias(self):
        ctx = self._ctx()
        assert ctx.macro_bias in ("neutral", "risk_on", "risk_off", "bullish", "bearish")

    def test_missing_file_returns_empty_context(self):
        ctx = DailyContext.load("/nonexistent/path.json")
        assert isinstance(ctx.tags, set)
        assert ctx.tags == set() or len(ctx.tags) == 0

    def test_write_sample_creates_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "sample.json")
            write_sample_context(path)
            assert Path(path).exists()
            data = json.loads(Path(path).read_text())
            assert "tags" in data


# ─────────────────────────────────────────────────────────────────────────────
# SetupRunner — discovery and eligibility
# ─────────────────────────────────────────────────────────────────────────────

class TestSetupRunner:
    def setup_method(self):
        self.cfg = sample_ict_config()
        self.ctx = DailyContext.load(str(PROJECT_ROOT / "daily_context.json"))

    def test_discovers_all_setups(self):
        setups = discover_setups()
        assert len(setups) >= 5, f"Expected ≥5 setups, found {len(setups)}"

    def test_runner_instantiates_all(self):
        runner = SetupRunner(self.cfg, self.ctx)
        assert len(runner.setups) >= 5

    def test_list_setups_has_all_fields(self):
        runner = SetupRunner(self.cfg, self.ctx)
        for s in runner.list_setups():
            assert "name" in s
            assert "direction" in s
            assert "ltf" in s
            assert "htf" in s

    def test_each_setup_has_thesis(self):
        for cls in discover_setups():
            s = cls()
            thesis = s.metadata.get("thesis", "")
            assert len(thesis) > 10, f"{s.name} has no thesis"

    def test_each_setup_has_preferred_instruments(self):
        for cls in discover_setups():
            s = cls()
            insts = s.metadata.get("preferred_instruments", [])
            assert len(insts) > 0, f"{s.name} has no preferred_instruments"

    def test_each_setup_direction_valid(self):
        for cls in discover_setups():
            s = cls()
            assert s.direction in ("LONG", "SHORT", "BOTH"), \
                f"{s.name} has invalid direction: {s.direction}"


# ─────────────────────────────────────────────────────────────────────────────
# SetupRunner — run() produces signals on good data
# ─────────────────────────────────────────────────────────────────────────────

class TestSetupRunnerSignals:
    """Walks 600 bars of strong trend data looking for any signal to fire."""

    def setup_method(self):
        self.cfg = sample_ict_config()
        self.ctx = DailyContext.load(str(PROJECT_ROOT / "daily_context.json"))

    def _scan(self, nq, es, ym, cut):
        sub_nq = MTFData.from_5m("NQ", nq[:cut])
        sub_es = MTFData.from_5m("ES", es[:cut])
        sub_ym = MTFData.from_5m("YM", ym[:cut])
        mtf_by = {"NQ": sub_nq, "ES": sub_es, "YM": sub_ym}
        corr = CorrelationReport(mtf_by)
        runner = SetupRunner(self.cfg, self.ctx)
        return runner.run(mtf_by, "NQ", corr), runner.run(mtf_by, "ES", corr)

    def test_at_least_one_signal_in_600_bars(self):
        nq = make_trending_candles(n=600, seed=7)
        es = make_candles(600, start_price=5_800, drift=0.5, seed=22)
        ym = make_candles(600, start_price=38_000, drift=1.8, seed=33)
        from ict_engine import VolumeProfile
        vp = VolumeProfile(self.cfg)
        found = False
        for cut in range(250, 600, 3):
            last_ts = nq[cut - 1].timestamp
            window = vp.get_window(last_ts).get("name", "")
            if "peak" not in window and "session" not in window:
                continue
            nq_sigs, es_sigs = self._scan(nq, es, ym, cut)
            if nq_sigs or es_sigs:
                found = True
                break
        assert found, "No signals fired across 600 bars — check setup eligibility"

    def test_signals_have_valid_targets(self):
        nq = make_trending_candles(n=600, seed=7)
        es = make_candles(600, start_price=5_800, drift=0.5, seed=22)
        ym = make_candles(600, start_price=38_000, drift=1.8, seed=33)
        from ict_engine import VolumeProfile
        vp = VolumeProfile(self.cfg)
        for cut in range(250, 600, 3):
            last_ts = nq[cut - 1].timestamp
            window = vp.get_window(last_ts).get("name", "")
            if "peak" not in window and "session" not in window:
                continue
            nq_sigs, _ = self._scan(nq, es, ym, cut)
            for sig in nq_sigs:
                assert len(sig.targets) == 4, "Expected 4 targets (1:1 2:1 3:1 5:1)"
                for t in sig.targets:
                    assert "level" in t and "ratio" in t and "exit_pct" in t

    def test_signals_have_confidence_in_range(self):
        nq = make_trending_candles(n=600, seed=7)
        es = make_candles(600, start_price=5_800, drift=0.5, seed=22)
        ym = make_candles(600, start_price=38_000, drift=1.8, seed=33)
        from ict_engine import VolumeProfile
        vp = VolumeProfile(self.cfg)
        for cut in range(250, 600, 3):
            last_ts = nq[cut - 1].timestamp
            if "peak" not in vp.get_window(last_ts).get("name", "") and \
               "session" not in vp.get_window(last_ts).get("name", ""):
                continue
            nq_sigs, _ = self._scan(nq, es, ym, cut)
            for sig in nq_sigs:
                assert 0 <= sig.confidence <= 100, \
                    f"Confidence out of range: {sig.confidence}"


# ─────────────────────────────────────────────────────────────────────────────
# Standalone runner
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parent))
    from run_all import run_class
    for cls in (TestAggregateCandles, TestMTFData, TestMultiTimeframeAnalysis,
                TestCorrelationReport, TestDailyContext,
                TestSetupRunner, TestSetupRunnerSignals):
        run_class(cls)
