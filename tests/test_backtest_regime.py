"""국면 판정 사후 검증 (§10.3) — 그 시점 데이터만으로 재계산, 이후 수익률·최대 낙폭 수기 계산, 이력 부족 표시."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

import backtest_data as BD
from anvil_hammer.backtest import regime_bt
from anvil_hammer.backtest.config import BacktestConfig
from anvil_hammer.config import load_config
from anvil_hammer.hammer import regime
from anvil_hammer.hammer.indicators import MacroPanel
from conftest import REPO

BT = BacktestConfig.model_validate({"start": "2021-01-01", "end": "2023-06-30"})


@pytest.fixture(scope="module")
def cfg():
    return load_config(REPO)


@pytest.fixture(scope="module")
def result(cfg):
    return regime_bt.run_regime_backtest(BD.regime_macro(), cfg, BT)


def test_forward_path_hand_calculation():
    idx = pd.to_datetime(["2020-01-31", "2020-02-14", "2020-02-28", "2020-03-31", "2020-04-30"])
    s = pd.Series([100.0, 90.0, 95.0, 80.0, 110.0], index=idx)
    r, d = regime_bt.forward_path(s, idx[0], 1)  # 1월 말 → 2월 말
    assert r == pytest.approx(-0.05) and d == pytest.approx(-0.10)
    r, d = regime_bt.forward_path(s, idx[0], 2)  # → 3월 말: 경로 최저 80 / 고점 100
    assert r == pytest.approx(-0.20) and d == pytest.approx(-0.20)
    r, d = regime_bt.forward_path(s, idx[0], 3)
    assert r == pytest.approx(0.10) and d == pytest.approx(-0.20)
    r, d = regime_bt.forward_path(s, idx[0], 6)  # 구간 끝 시세 없음 → 미완료
    assert math.isnan(r) and math.isnan(d)


def test_monthly_rows_cover_period_with_labels(result):
    m = result.monthly
    assert result.status == "ok"
    assert (
        m["date"].iloc[0].isoformat() == "2021-01-29"
        and m["date"].iloc[-1].isoformat() == "2023-06-30"
    )
    assert len(m) == 30 and m["label"].isin(regime_bt.LABELS).all()
    assert (m["coverage"] > 0).all()
    assert set(m["components_missing"].str.split(",").sum()) >= {
        "foreign_selling_z"
    }  # 수급 지표 없음


def test_labels_equal_assess_on_truncated_data(cfg, result):
    """보고서 경로(그 달 기준 MacroPanel → assess)와 같은 값 (같은 코드·같은 설정)."""
    mac = BD.regime_macro()
    mac["date"] = pd.to_datetime(mac["date"])
    hr = cfg.hammer_rules
    for row in result.monthly.iloc[[0, 14, 29]].itertuples():
        m = pd.Timestamp(row.date)
        panel = MacroPanel(mac[mac["date"] <= m], row.date, hr, 10, hr.zscore.min_history_years)
        res = regime.assess(panel, hr.regime, hr.stages)
        assert row.score == res.score and row.label == res.label


def test_no_future_information_leaks_into_regime(cfg, result):
    cut = pd.Timestamp("2022-03-31")
    mac = BD.regime_macro()
    mac["date"] = pd.to_datetime(mac["date"])
    poisoned = mac.copy()
    later = poisoned["date"] > cut
    poisoned.loc[later, "value"] = (
        poisoned.loc[later, "value"] * 10
    )  # 이후 값이 판정에 섞이면 점수가 바뀐다
    dirty = regime_bt.run_regime_backtest(poisoned, cfg, BT).monthly
    cols = [
        "date",
        "score",
        "label",
        "coverage",
        "components_used",
        "short_history",
        *[c for c in dirty if c.startswith("score_")],
    ]
    upto = result.monthly["date"] <= cut.date()
    pd.testing.assert_frame_equal(
        result.monthly.loc[upto, cols], dirty.loc[upto, cols], check_exact=True
    )
    # 결과 변수(이후 수익률)는 미래 시세를 쓰므로 달라지는 것이 맞다
    assert not np.allclose(
        result.monthly.loc[upto, "ret_6m"].tail(3), dirty.loc[upto, "ret_6m"].tail(3)
    )


def test_short_vkospi_history_is_flagged_and_excluded(result):
    m = result.monthly.set_index("date")
    has_vk = m["short_history"].str.contains("vkospi")
    assert has_vk.any() and not has_vk.iloc[:20].any()  # VKOSPI 는 마지막 약 1년만
    assert not m.loc[has_vk, "history_ok"].any()
    s = result.summary
    total = s[(s["subset"] == regime_bt.SUBSET_ALL) & (s["horizon_m"] == 1)]["n"].sum()
    ok = s[(s["subset"] == regime_bt.SUBSET_OK) & (s["horizon_m"] == 1)]["n"].sum()
    assert ok == total - int((has_vk & m["ret_1m"].notna()).sum())
    assert any("이력 부족" in n and "vkospi" in n for n in result.info["notes"])


def test_long_vkospi_history_is_not_flagged(cfg):
    res = regime_bt.run_regime_backtest(
        BD.regime_macro(vkospi_years=13), cfg, BT
    )  # 다른 지표와 같은 2011-01 시작
    assert not res.monthly["short_history"].str.contains("vkospi").any()
    assert "vkospi_z" in res.monthly["components_used"].iloc[-1]


def test_summary_matches_monthly_rows(result):
    m = result.monthly
    s = result.summary.set_index(["subset", "label", "horizon_m"])
    for lab in regime_bt.LABELS:
        g = m[m["label"] == lab]
        for h in (1, 3, 6):
            d = g[f"mdd_{h}m"].dropna()
            row = s.loc[(regime_bt.SUBSET_ALL, lab, h)]
            assert row["n"] == len(d)
            if len(d):
                assert row["mean_mdd"] == pytest.approx(d.mean())
                assert row["worst_mdd"] == pytest.approx(d.min())
                assert row["p_mdd_breach"] == pytest.approx((d <= -0.10).mean())
                assert row["mean_return"] == pytest.approx(g[f"ret_{h}m"].dropna().mean())


def test_crash_months_show_large_drawdown(result):
    m = result.monthly.set_index("date")
    jan = m.loc[pd.Timestamp("2021-12-31").date()]
    assert jan["mdd_3m"] < -0.15  # 2022-01~06 급락 구간을 포함


def test_missing_benchmark_or_macro_is_unavailable(cfg):
    assert regime_bt.run_regime_backtest(None, cfg, BT).status == "unavailable"
    mac = BD.regime_macro()
    res = regime_bt.run_regime_backtest(mac[mac["series_id"] != "kospi"], cfg, BT)
    assert res.status == "unavailable" and "kospi" in res.info["notes"][0]


def test_regime_backtest_is_deterministic(cfg, result):
    again = regime_bt.run_regime_backtest(BD.regime_macro(), cfg, BT)
    pd.testing.assert_frame_equal(result.monthly, again.monthly, check_exact=True)
    pd.testing.assert_frame_equal(result.summary, again.summary, check_exact=True)
