"""오너 어닝 DCF — 닫힌 형태(등비급수) 수기 계산과 일치, 시나리오 순서, 할인율·성장률 규칙 (§4.5)."""

from __future__ import annotations

import math

import pandas as pd
import pytest

import anvil_data as D
from anvil_hammer.anvil.stage import screen
from anvil_hammer.anvil.valuation import (
    DcfParams,
    dcf_value,
    discount_rate,
    growth_rate,
    scenario_params,
    valuate,
)
from anvil_hammer.config import ValuationConfig, ValuationScenarios, load_config

V = ValuationConfig()
S = ValuationScenarios()


def closed_form(oe0: float, g: float, r: float, gt: float, n: int = 10) -> float:
    q = (1 + g) / (1 + r)
    pv = oe0 * q * (1 - q**n) / (1 - q)
    tv = oe0 * (1 + g) ** n * (1 + gt) / (r - gt)
    return pv + tv / (1 + r) ** n


def test_dcf_matches_geometric_series():
    p = DcfParams(g=0.05, r=0.08, g_term=0.015)
    assert dcf_value(220.0, p) == pytest.approx(closed_form(220.0, 0.05, 0.08, 0.015), rel=1e-12)


def test_dcf_zero_growth_hand_value():
    # g = 0: 연금 현가 100 × (1 − 1.1^-10)/0.1 + TV 100 × 1.02/0.08 / 1.1^10
    p = DcfParams(g=0.0, r=0.10, g_term=0.02)
    expected = 100 * (1 - 1.1**-10) / 0.1 + 100 * 1.02 / 0.08 / 1.1**10
    assert dcf_value(100.0, p) == pytest.approx(expected, rel=1e-12)
    assert dcf_value(100.0, p) == pytest.approx(614.4567 + 491.5677, abs=1e-3)


def test_non_positive_owner_earnings_has_no_value():
    p = DcfParams(g=0.0, r=0.10, g_term=0.02)
    assert math.isnan(dcf_value(0.0, p))
    assert math.isnan(dcf_value(-5.0, p))
    assert math.isnan(dcf_value(float("nan"), p))


def test_discount_rate_rules():
    assert discount_rate(3.0, V)[0] == pytest.approx(0.08)  # 3% + 4%p = 7% < r_floor 8%
    assert discount_rate(4.5, V)[0] == pytest.approx(0.085)
    r, basis = discount_rate(float("nan"), V)
    assert r == V.r_floor and "결측" in basis


def test_growth_rate_rules():
    assert growth_rate(0.08, V) == (0.05, "g_cap 적용")
    assert growth_rate(-0.02, V)[0] == -0.02  # 역성장은 그대로 (보수적)
    assert growth_rate(float("nan"), V)[0] == 0.0


def test_scenarios_bracket_base():
    p = scenario_params(0.05, 0.09, V, S)
    assert p["bear"].g == pytest.approx(0.02) and p["bear"].r == pytest.approx(0.10)
    assert p["bull"].g == pytest.approx(0.07) and p["bull"].r == pytest.approx(0.08)
    ivs = [dcf_value(100.0, p[k]) for k in ("bear", "base", "bull")]
    assert ivs[0] < ivs[1] < ivs[2]


def test_bull_scenario_respects_r_floor():
    # 기준 r 이 r_floor(8%)이면 낙관 시나리오도 8% — g 만 오른다 (사양서 r = max(…, r_floor))
    p = scenario_params(0.05, 0.08, V, S)
    assert p["bull"].r == pytest.approx(V.r_floor)
    assert p["bull"].g == pytest.approx(0.07)


def test_scenario_discount_rate_keeps_terminal_spread():
    p = scenario_params(0.0, 0.03, ValuationConfig(r_floor=0.02, g_term=0.015), S)
    assert p["bull"].r == pytest.approx(0.025)  # g_term + 1%p 아래로 내려가지 않음


def test_margin_of_safety_and_badge_boundary():
    iv = dcf_value(100.0, DcfParams(g=0.0, r=0.10, g_term=0.02))
    m = pd.DataFrame(
        {"ticker": ["A", "B"], "owner_earnings": [100.0, 100.0], "oe_cagr": [0.0, 0.0]}
    )
    # r 은 국고채 6% + 4%p = 10%, g_term 0.02 → 위와 같은 IV. 시총을 안전마진 25% 직전·정확히로 둔다
    v = ValuationConfig(g_term=0.02)
    mktcap = pd.Series({"A": iv * 0.75, "B": iv * 0.75 + 1e-6})
    shares = pd.Series({"A": 10.0, "B": 10.0})
    df, info = valuate(m, mktcap, shares, 6.0, v, S)
    df = df.set_index("ticker")
    assert info["r_base"] == pytest.approx(0.10)
    assert df.loc["A", "margin_of_safety"] == pytest.approx(0.25)
    assert bool(df.loc["A", "price_badge"]) is True
    assert bool(df.loc["B", "price_badge"]) is False
    assert df.loc["A", "iv_per_share_base"] == pytest.approx(iv / 10)
    assert df.loc["A", "mos_bear"] < df.loc["A", "mos_base"] < df.loc["A", "mos_bull"]


def test_screen_valuation_for_fixture(project):
    res = screen(D.all_data(), D.ASOF, load_config(project), {})
    a = res.full.set_index("ticker").loc["100000"]
    # OE 220억, g = min(CAGR 8.3%, 5%) = 5%, r = max(3.0% + 4%p, 8%) = 8%, g_term 1.5%
    iv = closed_form(220 * D.E8, 0.05, 0.08, 0.015)
    assert a["iv_base"] == pytest.approx(iv, rel=1e-12)
    assert a["margin_of_safety"] == pytest.approx((iv - 3000 * D.E8) / iv)
    assert a["iv_per_share_base"] == pytest.approx(iv / 10_000_000)
    assert a["g_basis"] == "g_cap 적용"
    assert a["iv_bear"] < a["iv_base"] < a["iv_bull"]
    assert res.summary["assumptions"]["r_base"] == pytest.approx(0.08)
