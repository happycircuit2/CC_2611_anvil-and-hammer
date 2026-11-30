"""매크로 대시보드 (§5.2) — Z·변화율 수기 계산 일치, 창 경계, 파생 지표, 결측 처리."""

from __future__ import annotations

import statistics

import numpy as np
import pandas as pd
import pytest

from anvil_hammer.errors import ConfigError
from anvil_hammer.hammer.indicators import (
    MacroPanel,
    build_row,
    change_series,
    dashboard,
    dashboard_frame,
    expression_names,
    zscore_stats,
)
from anvil_hammer.hammer.stage import write_csv
from hammer_data import ASOF, bdays, macro_frame, month_ends, repo_rules, rules_with, series

PI = [3, 1, 4, 1, 5, 9, 2, 6, 5, 3, 5, 8, 9, 7, 9, 3, 2, 3, 8, 4, 6, 2, 6, 4]


def panel_of(data, rules=None, units=None, window=10, min_hist=1.0):
    return MacroPanel(macro_frame(data, units), ASOF, rules or repo_rules(), window, min_hist)


def defn(rules, sid):
    return next((b, d) for b, items in rules.indicators.items() for d in items if d.id == sid)


def row_for(panel, rules, sid, imbalance=2.0):
    block, d = defn(rules, sid)
    return build_row(panel, block, d, [1, 3, 12], imbalance)


# --------------------------------------------------------------------------- Z-점수
def test_zscore_matches_hand_calculation():
    rules = repo_rules()
    s = series(month_ends(24), PI)
    row = row_for(panel_of({"kr_cpi_yoy": s}), rules, "kr_cpi_yoy")
    mean, sd = statistics.mean(PI), statistics.stdev(PI)  # 표본 표준편차 (ddof=1)
    assert row.z == pytest.approx((PI[-1] - mean) / sd, abs=1e-9)
    assert row.z_mean == pytest.approx(mean, abs=1e-9)
    assert row.z_std == pytest.approx(sd, abs=1e-9)
    assert row.z_obs == 24
    assert row.short_history is True  # 약 1.9년 < 10년 창
    assert "짧은 이력" in row.note


def test_zscore_window_excludes_observations_older_than_ten_years():
    # 2014-12 ~ 2026-11 월말 144개. 앞 24개(2016-11-30 까지)는 극단값 → 창 (t − 3,652일, t] 밖
    idx = month_ends(144)
    vals = [1000.0] * 24 + (PI * 5)
    s = series(idx, vals)
    assert idx[23] == pd.Timestamp("2016-11-30")  # 정확히 t − 3,652일 (왼쪽 열린 구간 → 제외)
    st = zscore_stats(s, 10, 1.0)
    window = vals[24:]
    expected = (window[-1] - statistics.mean(window)) / statistics.stdev(window)
    assert st.z.iloc[-1] == pytest.approx(expected, abs=1e-9)
    assert int(st.count.iloc[-1]) == 120


def test_zscore_requires_min_history_and_observations():
    short = series(bdays(150), np.arange(150.0) % 7)  # 약 7개월
    st = zscore_stats(short, 10, 1.0)
    assert st.z.dropna().empty
    few = series(month_ends(7, ASOF), [1, 2, 3, 4, 5, 6, 7])  # 7개 < 최소 8개
    assert zscore_stats(few, 10, 0.1).z.dropna().empty


def test_zscore_of_constant_series_is_missing_not_spurious():
    # 1/3 은 이진 부동소수로 정확히 표현되지 않아 롤링 합에 오차가 쌓인다 → std 가 0 이 아닌 극소값
    s = series(bdays(400), [1 / 3] * 400)
    assert zscore_stats(s, 10, 1.0).z.dropna().empty


# --------------------------------------------------------------------------- 변화
def test_changes_month_end_anchor():
    idx = month_ends(15)
    vals = np.arange(15.0) ** 2  # 2025-09-30 .. 2026-11-30
    rules = repo_rules()
    row = row_for(panel_of({"kr_cpi_yoy": series(idx, vals)}), rules, "kr_cpi_yoy")
    # 11-30 → 1개월 전 10-31, 3개월 전 08-31 (월말 맞춤), 12개월 전 2025-11-30
    assert row.changes == {1: 196 - 169, 3: 196 - 121, 12: 196 - 4}
    assert row.direction == "up" and row.arrow == "↑"
    assert row.level == 196 and row.level_date == pd.Timestamp("2026-11-30")


def test_quarterly_one_month_change_is_missing():
    idx = pd.date_range(end="2026-09-30", periods=12, freq="QE")
    rules = repo_rules()
    row = row_for(
        panel_of({"household_credit_yoy": series(idx, np.arange(12.0))}),
        rules,
        "household_credit_yoy",
    )
    assert row.changes[1] is None
    assert row.changes[3] == 1.0 and row.changes[12] == 4.0
    assert row.freq == "Q"


def test_daily_change_uses_last_observation_on_or_before_target():
    idx = bdays(300)
    s = series(idx, np.arange(300.0))
    chg = change_series(s, 1)
    target = pd.Timestamp(ASOF) - pd.DateOffset(months=1)  # 2026-10-30 (금)
    prev = s[s.index <= target].iloc[-1]
    assert chg.iloc[-1] == s.iloc[-1] - prev
    pct = change_series(s, 1, pct=True)
    assert pct.iloc[-1] == pytest.approx((s.iloc[-1] / prev - 1) * 100)


def test_change_is_missing_when_previous_value_is_too_old():
    idx = pd.DatetimeIndex(["2026-08-01", "2026-10-15", "2026-11-30"])
    chg = change_series(series(idx, [1.0, 2.0, 3.0]), 1)
    # 11-30 → 10-31 이하 마지막 값은 10-15 (16일 전) > 허용 10일 → 결측
    assert np.isnan(chg.iloc[-1])


# --------------------------------------------------------------------------- 플래그·방향
def test_imbalance_flag_is_inclusive_at_threshold():
    rules = repo_rules()
    p = panel_of({"kr_cpi_yoy": series(month_ends(24), PI)})
    z = row_for(p, rules, "kr_cpi_yoy").z
    assert row_for(p, rules, "kr_cpi_yoy", imbalance=abs(z)).imbalance is True
    assert row_for(p, rules, "kr_cpi_yoy", imbalance=abs(z) + 1e-6).imbalance is False


def test_flat_direction():
    rules = repo_rules()
    row = row_for(
        panel_of({"bok_base_rate": series(bdays(400), [2.5] * 400)}), rules, "bok_base_rate"
    )
    assert row.direction == "flat" and row.arrow == "→"
    assert row.z is None  # 상수 → std 0 → Z 결측


def test_stale_flag():
    rules = repo_rules()
    s = series(bdays(300, pd.Timestamp("2026-10-30")), np.arange(300.0))
    row = row_for(panel_of({"usdkrw": s}), rules, "usdkrw")
    assert row.stale is True and "오래된 값" in row.note


# --------------------------------------------------------------------------- 파생 지표
def test_derived_mixed_frequency_asof_alignment():
    fed = series(pd.DatetimeIndex(["2026-09-30", "2026-10-31"]), [4.0, 3.9])
    bok_idx = pd.bdate_range("2026-10-01", "2026-11-27")
    bok = series(bok_idx, np.where(bok_idx < "2026-11-01", 2.5, 2.25))
    p = panel_of(
        {"fed_funds": fed, "bok_base_rate": bok}, units={"fed_funds": "%", "bok_base_rate": "%"}
    )
    gap = p.series("us_kr_rate_gap")
    assert gap.index[0] == pd.Timestamp("2026-10-01")  # 두 피연산자가 모두 시작된 뒤부터
    assert gap[pd.Timestamp("2026-10-15")] == pytest.approx(4.0 - 2.5)  # 9월 연방기금금리 유지
    assert gap.iloc[-1] == pytest.approx(3.9 - 2.25)
    assert p.units["us_kr_rate_gap"] == "%"
    assert p.sources["us_kr_rate_gap"] == "derived"


def test_derived_with_missing_operand_is_missing():
    p = panel_of({"ktb_10y": series(bdays(10), np.ones(10))})
    assert not p.has("ktb_term_spread")
    assert any("ktb_term_spread" in n for n in p.notes)


@pytest.mark.parametrize(
    "expr, msg",
    [
        ("fed_funds ** 2", "허용되지 않은"),
        ("__import__('os')", "허용되지 않은"),
        ("fed_funds.real", "허용되지 않은"),
        ("fed_funds -", "해석할 수 없음"),
        ("True + fed_funds", "허용되지 않은"),
    ],
)
def test_derived_expression_rejects_unsafe_syntax(expr, msg):
    with pytest.raises(ConfigError, match=msg):
        expression_names(expr, "x")


def test_derived_expression_names():
    assert expression_names("-(a - b) * 2 / c + 1.5") == ["a", "b", "c"]


def _rules_with_derived(extra):
    base = repo_rules().model_dump(mode="python")["indicators"]
    base["rates"] = base["rates"] + extra
    return rules_with(indicators=base)


def test_derived_unknown_name_and_cycle_are_config_errors():
    with pytest.raises(ConfigError, match="알 수 없는 지표"):
        MacroPanel(None, ASOF, _rules_with_derived([{"id": "x", "derived": "nope - 1"}]), 10, 1)
    cyc = [{"id": "a1", "derived": "b1 + 1"}, {"id": "b1", "derived": "a1 - 1"}]
    with pytest.raises(ConfigError, match="순환"):
        MacroPanel(None, ASOF, _rules_with_derived(cyc), 10, 1)


def test_derived_of_derived_is_resolved():
    rules = _rules_with_derived([{"id": "gap_x2", "derived": "us_kr_rate_gap * 2"}])
    fed = series(month_ends(3), [4.0, 4.0, 4.0])
    bok = series(month_ends(3), [3.0, 3.0, 2.5])
    p = MacroPanel(macro_frame({"fed_funds": fed, "bok_base_rate": bok}), ASOF, rules, 10, 1)
    assert p.series("gap_x2").iloc[-1] == pytest.approx(3.0)


# --------------------------------------------------------------------------- 대시보드 표
def test_dashboard_keeps_missing_indicators_and_writes_dash(tmp_path):
    rules = repo_rules()
    rows = dashboard(
        panel_of({"usdkrw": series(bdays(300), np.arange(300.0))}), rules, 2.0, [1, 3, 12]
    )
    ids = [r.id for r in rows]
    assert ids == rules.indicator_ids()  # 설정 순서 그대로
    missing = [r for r in rows if r.status == "missing"]
    assert len(missing) == len(ids) - 1
    df = dashboard_frame(rows, [1, 3, 12])
    path = tmp_path / "d.csv"
    write_csv(df, path)
    text = path.read_text(encoding="utf-8")
    line = next(ln for ln in text.splitlines() if ln.startswith("rates,bok_base_rate"))
    assert ",—," in line and line.endswith("데이터 결측")
    back = pd.read_csv(path, na_values=["—"])
    assert back.loc[back["id"] == "usdkrw", "chg_1m"].notna().all()


def test_derived_stops_when_an_operand_goes_stale():
    fed = series(month_ends(12, pd.Timestamp("2026-03-31")), np.full(12, 4.0))  # 3월 이후 갱신 없음
    bok = series(bdays(400), np.full(400, 2.5))
    rules = repo_rules()
    p = panel_of({"fed_funds": fed, "bok_base_rate": bok}, rules)
    gap = p.series("us_kr_rate_gap")
    assert gap.index[-1] <= pd.Timestamp("2026-07-09")  # 3-31 + 월 자료 오래된 값 기준 100일
    row = row_for(p, rules, "us_kr_rate_gap")
    assert row.stale is True and "오래된 값" in row.note
