"""붐-버스트 단계 추정 (§5.3 b) — 판정표·신뢰도·신호 추출·방향 반전."""

from __future__ import annotations

import numpy as np
import pytest

from anvil_hammer.config import ThemeSignals
from anvil_hammer.hammer.indicators import MacroPanel
from anvil_hammer.hammer.reflexivity import confidence, decide, estimate_stage
from hammer_data import ASOF, bdays, macro_frame, month_ends, repo_rules, series, wave

RULES = repo_rules()
SIG = ThemeSignals(
    price="kospi", crowding=["margin_debt_to_mktcap"], fundamentals={"exports_yoy": 1}
)
T, F, N = True, False, None


@pytest.mark.parametrize(
    "above, crossed, surge, extreme, dropping, weak, stage",
    [
        (N, N, N, N, N, N, None),  # 가격 추세 결측
        (F, T, N, N, T, N, 3),  # 아래 + 최근 이탈 + 쏠림 급감
        (F, T, N, N, N, N, 3),  # 쏠림 결측은 막지 않음
        (F, T, N, N, F, N, 0),  # 쏠림 급감 아님 → 반전 아님
        (F, F, N, N, T, N, 0),  # 이탈 없음
        (T, N, T, T, N, T, 2),  # 급등 + 쏠림 극단 + 펀더멘털 정체
        (T, N, T, N, N, N, 2),  # 급등만 확인, 나머지 결측
        (T, N, N, T, N, N, 2),  # 쏠림 극단만 확인
        (T, N, T, T, N, F, 1),  # 펀더멘털 개선 → 괴리 아님
        (T, N, F, T, N, T, 1),  # 급등 아님 → 괴리 아님
        (T, N, T, F, N, T, 1),  # 쏠림 극단 아님
        (T, N, N, N, N, N, 1),  # 긍정 근거 없음
        (T, N, F, F, N, T, 1),
    ],
)
def test_decision_table(above, crossed, surge, extreme, dropping, weak, stage):
    assert decide(above, crossed, surge, extreme, dropping, weak) == stage


@pytest.mark.parametrize(
    "above, surge, extreme, weak, conf",
    [
        (T, T, T, T, "high"),
        (T, N, T, T, "medium"),
        (T, T, T, N, "medium"),
        (T, N, T, N, "low"),
        (T, T, N, T, "low"),  # 쏠림 결측 → low (지시 사항)
        (N, T, T, T, "low"),
    ],
)
def test_confidence(above, surge, extreme, weak, conf):
    assert confidence(above, surge, extreme, weak) == conf


def panel(data):
    return MacroPanel(macro_frame(data), ASOF, RULES, 10, 1.0)


def test_missing_price_signal_gives_no_stage():
    est = estimate_stage(panel({}), "gold", ThemeSignals(), RULES.stages)
    assert est.stage is None and est.label == "—" and est.confidence == "low"
    est = estimate_stage(panel({}), "kospi_beta", SIG, RULES.stages)
    assert est.stage is None and any("가격(kospi)" in m for m in est.missing)


def test_short_history_price_cannot_form_200dma():
    est = estimate_stage(
        panel({"kospi": series(bdays(150), np.arange(150.0) + 100)}), "k", SIG, RULES.stages
    )
    assert est.stage is None and any("200일선" in m for m in est.missing)


def test_long_decline_is_stage_zero_and_short_view_flips():
    n = 600
    p = panel({"kospi": series(bdays(n), wave(n, 300, 2, 40, -0.2))})
    long_ = estimate_stage(p, "kospi_beta", SIG, RULES.stages, 1)
    assert long_.stage == 0 and long_.signals["trend_gap_pct"] < 0
    short = estimate_stage(p, "kospi_beta", SIG, RULES.stages, -1)
    assert short.signals["trend_gap_pct"] > 0 and short.stage in (1, 2)
    assert any("숏 방향" in m for m in short.missing) and short.confidence == "low"


def test_recent_break_below_ma_is_reversal():
    n = 600
    vals = wave(n, 100, 1, 30, 0.1)
    vals[-20:] = vals[-21] * 0.7  # 최근 30% 급락 → 200일선 아래로 이탈
    est = estimate_stage(panel({"kospi": series(bdays(n), vals)}), "kospi_beta", SIG, RULES.stages)
    assert est.stage == 3
    assert any("최근 이탈" in e for e in est.evidence)


def test_surge_with_extreme_crowding_and_weak_fundamentals_is_stage_two_high_confidence():
    n = 700
    vals = wave(n, 100, 3, 50, 0.01)
    vals[-63:] = vals[-64] * np.linspace(1.0, 1.6, 63)  # 마지막 3개월 60% 급등
    crowd = wave(48, 1.0, 0.05, 7)
    crowd[-1] = 3.0  # 쏠림 극단
    exports = wave(48, 10, 1, 9)
    exports[-1] = exports[-4] - 5  # 3개월 둔화
    p = panel(
        {
            "kospi": series(bdays(n), vals),
            "margin_debt_to_mktcap": series(month_ends(48), crowd),
            "exports_yoy": series(month_ends(48), exports),
        }
    )
    est = estimate_stage(p, "kospi_beta", SIG, RULES.stages)
    assert est.signals["surge_z"] >= RULES.stages.price_surge_z
    assert est.signals["crowding_z"] >= RULES.stages.crowding_z_extreme
    assert est.signals["fundamental_score"] <= 0
    assert est.stage == 2 and est.confidence == "high"
    assert est.to_dict()["note"] == "단계 추정 — 확정 신호 아님"


def test_uptrend_without_surge_is_stage_one():
    n = 700
    p = panel({"kospi": series(bdays(n), wave(n, 100, 3, 50, 0.03))})
    est = estimate_stage(p, "kospi_beta", SIG, RULES.stages)
    assert est.signals["trend_gap_pct"] > 0
    assert est.signals["surge_z"] < RULES.stages.price_surge_z
    assert est.stage == 1
    assert est.confidence == "low"  # 쏠림 결측


def test_inverse_priced_theme_uses_price_sign():
    # 금리 하락 = 채권 가격 상승 (kr_duration, price_sign −1)
    n = 600
    sig = ThemeSignals(price="ktb_10y", price_sign=-1)
    p = panel({"ktb_10y": series(bdays(n), wave(n, 4.0, 0.02, 40, -0.002))})
    est = estimate_stage(p, "kr_duration", sig, RULES.stages)
    assert est.signals["trend_gap_pct"] > 0 and est.stage in (1, 2)
    assert any("가격 반대 방향 기준" in e for e in est.evidence)


def test_fundamentals_ignore_change_older_than_latest_observation():
    n = 600
    exports = series(month_ends(24).delete(-2), wave(23, 10, 1, 9))  # 마지막 직전 월 결측
    p = panel({"kospi": series(bdays(n), wave(n, 100, 3, 50, 0.03)), "exports_yoy": exports})
    sig = ThemeSignals(price="kospi", fundamentals={"exports_yoy": 1})
    rules = RULES.stages.model_copy(update={"lookback_months": 1})
    est = estimate_stage(p, "kospi_beta", sig, rules)
    assert "fundamental_score" not in est.signals
    assert any("펀더멘털" in m for m in est.missing)
