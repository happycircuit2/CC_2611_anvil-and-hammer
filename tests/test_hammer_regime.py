"""국면 판정 (§5.3 a) — 0~100 스케일, 경계값 40/60, 가중치 재정규화, 결측."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from anvil_hammer.config import RegimeRules
from anvil_hammer.errors import ConfigError
from anvil_hammer.hammer import regime
from anvil_hammer.hammer.indicators import MacroPanel
from hammer_data import ASOF, bdays, macro_frame, repo_rules, series

RULES = repo_rules()


def assess(data):
    p = MacroPanel(macro_frame(data), ASOF, RULES, 10, 1.0)
    return regime.assess(p, RULES.regime, RULES.stages)


@pytest.mark.parametrize(
    "score, label",
    [
        (0.0, "Risk-On"),
        (39.99, "Risk-On"),
        (39.9999994, "Risk-On"),  # 소수 6자리 반올림 → 39.999999
        (39.9999996, "Neutral"),  # 반올림 → 40.0 (경계 포함)
        (40.0, "Neutral"),
        (50.0, "Neutral"),
        (60.0, "Neutral"),
        (60.0000004, "Neutral"),  # 반올림 → 60.0
        (60.000001, "Risk-Off"),
        (100.0, "Risk-Off"),
    ],
)
def test_classify_boundaries(score, label):
    assert regime.classify(score, 40, 60) == label


@pytest.mark.parametrize(
    "z, score", [(0, 50), (0.4, 60), (-0.4, 40), (2, 100), (3, 100), (-2, 0), (-5, 0)]
)
def test_score_scale(z, score):
    assert regime.to_score(z, 25.0) == pytest.approx(score)


def spike(n=300, last=1.0):
    """0 이 n−1 개 이어진 뒤 마지막 값 last — 마지막 Z = sign(last)·(n−1)/√n (수기 계산 가능)."""
    vals = np.zeros(n)
    vals[-1] = last
    return series(bdays(n), vals)


def test_trend_component_and_renormalisation():
    gap = series(bdays(10), [1, 1, 1, 1, 1, 1, 1, 1, 1, -5.0])
    res = assess({"kospi_200dma_gap": gap, "vkospi": spike()})
    comps = {c.name: c for c in res.components}
    assert comps["trend_down"].stress_z == pytest.approx(1.0)  # −(−5%) / 5%p
    assert comps["trend_down"].score == pytest.approx(75.0)
    assert comps["vkospi_z"].stress_z == pytest.approx(299 / np.sqrt(300))
    assert comps["vkospi_z"].score == 100.0  # 포화
    w_t, w_v = RULES.regime.weights["trend_down"], RULES.regime.weights["vkospi_z"]
    assert res.coverage == pytest.approx(w_t + w_v)
    assert res.score == pytest.approx((w_t * 75 + w_v * 100) / (w_t + w_v), abs=1e-6)
    assert res.label == "Risk-Off"
    assert set(res.excluded) == {"rate_spike", "fx_spike_z", "foreign_selling_z"}
    assert any("판정 근거 부족" in n for n in res.notes)  # coverage 0.45 < 0.5


def test_foreign_selling_sign():
    sell = assess({"foreign_net_buy_20d": spike(last=-1.0)})
    buy = assess({"foreign_net_buy_20d": spike(last=+1.0)})
    assert sell.score == 100.0 and sell.label == "Risk-Off"
    assert buy.score == 0.0 and buy.label == "Risk-On"


def test_change_based_components_use_change_z():
    # 국고채 3년: 평탄 후 마지막 날 급등 → 1개월 변화 Z 큰 양수 → 금리 급등 스트레스
    idx = bdays(400)
    vals = 3.0 + 0.01 * np.sin(np.arange(400) / 7.0)
    vals[-1] = 4.0
    res = assess({"ktb_3y": series(idx, vals)})
    comp = next(c for c in res.components if c.name == "rate_spike")
    assert comp.available and comp.stress_z > 2
    assert "ktb_3y_chg_1m_z" in comp.inputs and "ktb_10y_chg_1m_z" not in comp.inputs


def test_stale_inputs_are_excluded():
    gap = series(bdays(10, pd.Timestamp("2026-11-10")), [-5.0] * 10)  # asof 보다 20일 전
    res = assess({"kospi_200dma_gap": gap})
    assert res.label is None and res.score is None
    assert res.label_for_allocation == "Neutral"


def test_all_missing_gives_no_regime():
    res = assess({})
    assert res.label is None and res.coverage == 0.0
    assert res.label_for_allocation == "Neutral"
    assert "모든 구성요소 결측" in res.notes[0]


def test_trend_falls_back_to_kospi_when_gap_missing():
    k = series(bdays(260), np.linspace(100, 200, 260))
    res = assess({"kospi": k})
    comp = next(c for c in res.components if c.name == "trend_down")
    assert comp.available and comp.stress_z < 0  # 상승 추세 → 위험 낮음


def test_unknown_weight_key_is_config_error():
    bad = RegimeRules(
        thresholds={"risk_on_below": 40, "risk_off_above": 60},
        weights={"trend_down": 0.5, "bogus": 0.5},
    )
    with pytest.raises(ConfigError, match="bogus"):
        regime.validate(bad)


def test_trend_uses_configured_ma_length_from_kospi():
    from anvil_hammer.config import StageRules

    k = series(bdays(260), np.r_[np.full(140, 100.0), np.full(120, 90.0)])
    p = MacroPanel(macro_frame({"kospi": k}), ASOF, RULES, 10, 1.0)
    st = StageRules(trend_ma_days=120)
    comp = next(c for c in regime.assess(p, RULES.regime, st).components if c.name == "trend_down")
    assert comp.inputs["ma_days"] == 120
    assert comp.inputs["kospi_ma_gap_pct"] == pytest.approx(0.0)  # 최근 120일 평균 = 90


def test_vkospi_missing_is_excluded_and_weights_renormalised():
    # KRX 파생상품지수 미승인 등으로 VKOSPI 가 결측이어도 국면은 나머지 구성요소로 판정된다
    gap = series(bdays(10), [-5.0] * 10)
    res = assess({"kospi_200dma_gap": gap, "foreign_net_buy_20d": spike(last=-1.0)})
    assert "vkospi_z" in res.excluded
    w = RULES.regime.weights
    assert res.coverage == pytest.approx(w["trend_down"] + w["foreign_selling_z"])
    expected = (w["trend_down"] * 75 + w["foreign_selling_z"] * 100) / res.coverage
    assert res.score == pytest.approx(expected, abs=1e-6)
    comp = next(c for c in res.components if c.name == "vkospi_z")
    assert comp.score is None and "VKOSPI" in comp.note
