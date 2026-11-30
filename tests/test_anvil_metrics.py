"""모루 지표 — 고정 스냅샷(tests/anvil_data.py)의 수기 계산값과 일치하는지 (사양서 §10.1)."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

import anvil_data as D
from anvil_hammer.anvil.metrics import (
    COVERAGE_CAP,
    MAINT_K,
    MAINT_MIN,
    cagr,
    latest_macro,
    owner_earnings,
)
from anvil_hammer.anvil.stage import screen
from anvil_hammer.config import load_config

E8 = D.E8


@pytest.fixture
def result(project):
    return screen(D.all_data(), D.ASOF, load_config(project), {})


def row(res, ticker):
    full = res.full.set_index("ticker")
    return full.loc[ticker]


def test_roe_mean_and_std_hand_calculated(result):
    a = row(result, "100000")
    # ROE_t = 순이익_t / ((자본_t-1 + 자본_t) / 2), 2024 순이익은 asof 이전 정정본 180
    roe = [150 / 1050, 160 / 1150, 170 / 1250, 180 / 1350, 200 / 1450]
    assert a["roe_mean"] == pytest.approx(sum(roe) / 5, rel=1e-12)
    mu = sum(roe) / 5
    assert a["roe_std"] == pytest.approx(math.sqrt(sum((x - mu) ** 2 for x in roe) / 5), rel=1e-9)
    assert a["loss_years"] == 0


def test_roic_gpm_capex(result):
    a = row(result, "100000")
    ic = [1100 + 200, 1200 + 200, 1300 + 200, 1400 + 200, 1500 + 200]  # 자본 + 차입 300 − 현금 100
    op = [200, 210, 220, 230, 260]
    roic = [o * 0.78 / c for o, c in zip(op, ic, strict=True)]
    assert a["roic"] == pytest.approx(sum(roic) / 5, rel=1e-12)
    assert a["gpm_std"] == pytest.approx(0.0, abs=1e-15)  # 매출총이익률 40% 일정
    capex = [40, 45, 60, 50, 30]
    sales = [1000, 1050, 1100, 1150, 1200]
    assert a["capex_to_sales"] == pytest.approx(
        np.mean([c / s for c, s in zip(capex, sales, strict=True)]), rel=1e-12
    )
    assert a["capex_to_dep"] == pytest.approx(np.mean([c / 50 for c in capex]), rel=1e-12)


def test_owner_earnings_and_cash_conversion(result):
    a = row(result, "100000")
    # 2025: 순이익 200 + 감가상각 50 − min(CAPEX 30, 감가상각 50) = 220
    assert a["owner_earnings"] == pytest.approx(220 * E8)
    assert a["oe_margin"] == pytest.approx(220 / 1200)
    assert not a["oe_lower_bound"]
    # 2021 오너 어닝 160 → 4년 CAGR
    assert a["oe_cagr"] == pytest.approx((220 / 160) ** 0.25 - 1)
    # C2 = Σ영업현금흐름 / Σ순이익
    assert a["ocf_to_ni"] == pytest.approx(
        (180 + 190 + 200 + 210 + 230) / (150 + 160 + 170 + 180 + 200)
    )


def test_owner_earnings_rules():
    assert owner_earnings(100.0, 30.0, 50.0, MAINT_MIN, 1.0) == (100.0, False)  # D < CAPEX
    assert owner_earnings(100.0, 30.0, 10.0, MAINT_MIN, 1.0) == (120.0, False)  # D > CAPEX
    assert owner_earnings(100.0, 30.0, 10.0, MAINT_K, 0.5) == (115.0, False)
    # 감가상각비 결측 → 보수적 하한 = 순이익 (min 규칙·k ≤ 1), k > 1 이면 하한 없음
    assert owner_earnings(100.0, float("nan"), 10.0, MAINT_MIN, 1.0) == (100.0, True)
    assert owner_earnings(100.0, float("nan"), 10.0, MAINT_K, 1.0) == (100.0, True)
    v, low = owner_earnings(100.0, float("nan"), 10.0, MAINT_K, 1.2)
    assert math.isnan(v) and not low


def test_financial_strength(result):
    a = row(result, "100000")
    assert a["net_debt"] == pytest.approx(200 * E8)
    assert a["ebitda"] == pytest.approx(310 * E8)
    assert a["net_debt_to_ebitda"] == pytest.approx(200 / 310)
    assert a["interest_coverage"] == pytest.approx(260 / 20)
    f = row(result, "600000")  # 무차입·이자비용 결측 → 상한, 감가상각 결측 → EBITDA 하한
    assert f["interest_coverage"] == COVERAGE_CAP
    assert f["net_debt"] == pytest.approx(-500 * E8)
    assert f["ebitda_lower_bound"] and f["oe_lower_bound"]
    assert f["owner_earnings"] == pytest.approx(110 * E8)


def test_one_dollar_and_dilution(result):
    a = row(result, "100000")
    retained = (150 + 160 + 170 + 180 + 200) - 5 * 50
    assert a["one_dollar"] == pytest.approx((3000 - 2000) / retained)
    assert a["share_change"] == pytest.approx(10_000_000 / 9_800_000 - 1)
    assert a["anchor_years"] == 5
    assert a["div_streak"] == 5
    assert a["cancel_count"] == 1  # asof 이후 소각 공시는 세지 않는다
    b = row(result, "200000")  # 주식 수 2배 + 무상증자 공시 → 판정 불가
    assert math.isnan(b["share_change"])
    assert b["div_streak"] == 0


def test_value_metrics(result):
    a = row(result, "100000")
    assert a["oe_yield"] == pytest.approx(220 / 3000)
    assert a["ktb_spread"] == pytest.approx(220 / 3000 - 0.030)  # 12-04 값(9.9%)은 asof 이후
    assert a["ev_ebit"] == pytest.approx((3000 + 200) / 260)
    assert a["pbr"] == pytest.approx(3000 / 1500)
    bank = row(result, "300000")
    assert bank["track"] == "financial"
    assert bank["earnings_yield"] == pytest.approx(900 / 5000)
    assert bank["ktb_spread"] == pytest.approx(900 / 5000 - 0.030)  # 금융 트랙은 순이익 수익률
    assert bank["pbr"] == pytest.approx(0.5)


def test_point_in_time_excludes_future_filings(result):
    a = row(result, "100000")
    assert a["latest_fy"] == 2025  # 2027-03 접수 2026 사업보고서 배제
    # 2026-12-15 접수 2025 정정본(순이익 999)이 섞였다면 ROE·오너 어닝이 달라진다
    assert a["owner_earnings"] == pytest.approx(220 * E8)
    assert "2025:0.137931" in a["roe_by_year"]


def test_pit_uses_amendment_known_at_asof(result):
    # asof 2026-11-30: 2024년 정정본(2025-05-02 접수, 순이익 180)이 원본(175)을 대신한다
    assert "2024:0.133333" in row(result, "100000")["roe_by_year"]  # 180/1350
    # 정정 접수일 이전 asof 에서는 원본 175 — 연도별 ROE 를 같은 함수로 계산
    from datetime import date

    from anvil_hammer.anvil.metrics import roe_series
    from anvil_hammer.anvil.universe import annual_frame
    from anvil_hammer.data.pit import point_in_time

    early = annual_frame(point_in_time(D.fundamentals(), date(2025, 4, 30)))
    rows = early[early.ticker == "100000"].set_index("fiscal_year")
    assert rows.index.max() == 2024
    assert roe_series(rows, [2024]) == [pytest.approx(175 / 1350)]


def test_latest_macro_ignores_future():
    v, d = latest_macro(D.macro(), "ktb_10y", D.ASOF)
    assert v == 3.0 and d.isoformat() == "2026-11-27"
    v, d = latest_macro(None, "ktb_10y", D.ASOF)
    assert math.isnan(v) and d is None


def test_cagr_edge_cases():
    assert cagr(100.0, 121.0, 2) == pytest.approx(0.1)
    assert math.isnan(cagr(-1.0, 121.0, 2))
    assert math.isnan(cagr(100.0, float("nan"), 2))


def test_missing_values_recorded_with_reason(result):
    why = result.summary  # 요약은 사유 표를 직접 담지 않는다 — 관문 상세에서 확인
    assert why["funnel"]["universe"] == 4
    det = result.gate_detail.set_index(["ticker", "gate"])
    reason = det.loc[("200000", "share_dilution_max"), "reason"]
    assert det.loc[("200000", "share_dilution_max"), "result"] == "na"
    assert "액면분할" in reason


def test_metrics_frame_has_no_inf(result):
    num = result.full.select_dtypes("number")
    assert not np.isinf(num.to_numpy(dtype=float)).any()
    assert isinstance(result.full, pd.DataFrame)


def test_data_flags_for_suspicious_equity():
    from anvil_hammer.anvil.metrics import data_flags

    flags = data_flags([2020, 2021, 2022], [117.0, 117.0, 4467.0], [0.6, 1.6, 0.05])
    assert any("자기자본 급변 2021→2022" in f for f in flags)
    assert any("ROE 절댓값 100% 초과 [2021]" in f for f in flags)
    assert data_flags([2020, 2021], [100.0, 110.0], [0.1, 0.12]) == []
