"""검증 통계 도우미 — 분위 배정, Newey-West t, 최대 낙폭 (수기 계산값과 일치)."""

from __future__ import annotations

import math

import pandas as pd
import pytest

from anvil_hammer.backtest import stats


def test_quantiles_top_is_one_and_ties_break_by_ticker():
    s = pd.Series([5.0, 4.0, 3.0, 2.0, 1.0, float("nan")])
    t = pd.Series(["E", "D", "C", "B", "A", "Z"])
    q = stats.assign_quantiles(s, t, 5)
    assert q.tolist()[:5] == [1, 2, 3, 4, 5]
    assert q.isna().tolist() == [False] * 5 + [True]
    tie = stats.assign_quantiles(pd.Series([1.0, 1.0]), pd.Series(["B", "A"]), 2)
    assert tie.tolist() == [2, 1]  # 동점이면 ticker 오름차순이 앞(상위)


def test_quantile_sizes_differ_by_at_most_one():
    n = 11
    q = stats.assign_quantiles(
        pd.Series(range(n), dtype="float64"), pd.Series([f"{i:02d}" for i in range(n)]), 5
    )
    sizes = q.value_counts().sort_index().tolist()
    assert sizes == [3, 2, 2, 2, 2] and sum(sizes) == n


def test_quantiles_do_not_depend_on_input_order():
    s = pd.Series([0.3, 0.9, 0.1, 0.5, 0.7, 0.2])
    t = pd.Series(list("abcdef"))
    q1 = stats.assign_quantiles(s, t, 3)
    perm = [5, 3, 1, 0, 4, 2]
    q2 = stats.assign_quantiles(
        s.iloc[perm].reset_index(drop=True), t.iloc[perm].reset_index(drop=True), 3
    )
    assert dict(zip(t, q1, strict=True)) == dict(zip(t.iloc[perm], q2, strict=True))


def test_newey_west_matches_hand_calculation():
    x = [1.0, 2.0, 3.0, 4.0]
    # μ = 2.5, e = [−1.5, −0.5, 0.5, 1.5], γ0 = 5/4, γ1 = (0.75 − 0.25 + 0.75)/4 = 0.3125
    # 지연 1: var = γ0 + 2·(1 − 1/2)·γ1 = 1.5625 → se = √(1.5625/4) = 0.625 → t = 4.0
    assert stats.newey_west_t(x, 1) == pytest.approx(4.0)
    # 지연 0 = 보통 t (모분산): se = √(1.25/4)
    assert stats.newey_west_t(x, 0) == pytest.approx(2.5 / math.sqrt(1.25 / 4))


def test_newey_west_needs_enough_observations_and_ignores_nan():
    assert math.isnan(stats.newey_west_t([0.1, 0.2], 1))
    assert stats.newey_west_t([1.0, float("nan"), 2.0, 3.0, 4.0], 1) == pytest.approx(4.0)
    assert math.isnan(stats.newey_west_t([1.0, 1.0, 1.0, 1.0], 1))  # 분산 0


def test_max_drawdown():
    assert stats.max_drawdown(pd.Series([100, 120, 90, 130, 65])) == pytest.approx(65 / 130 - 1)
    assert stats.max_drawdown(pd.Series([100, 90])) == pytest.approx(-0.1)
    assert stats.max_drawdown(pd.Series([100, 110, 120])) == 0.0
    assert math.isnan(stats.max_drawdown(pd.Series([100.0])))


def test_share_and_mean_helpers():
    assert stats.share([True, False, True, True]) == 0.75
    assert stats.share([True, False], valid=[False, True]) == 0.0
    assert math.isnan(stats.share([]))
    assert math.isnan(stats.mean_or_nan([float("nan")]))
    assert stats.median_or_nan([3.0, 1.0, 2.0]) == 2.0
