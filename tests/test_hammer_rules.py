"""반증 규칙 파서·평가 (§5.5) — 정상·경계·오류 입력."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from anvil_hammer.errors import ConfigError
from anvil_hammer.hammer.indicators import MacroPanel
from anvil_hammer.hammer.rules import Rule, RuleSyntaxError, evaluate_rule, parse_rule
from hammer_data import ASOF, bdays, macro_frame, month_ends, repo_rules, series


# --------------------------------------------------------------------------- 파서: 정상
@pytest.mark.parametrize(
    "text, expected",
    [
        ("close < 1350 for 5 days", ("level", None, "<", 1350.0, 5, "obs")),
        ("change_3m <= -0.5", ("change", 3, "<=", -0.5, None, None)),
        ("  Z >= 2.5 ", ("z", None, ">=", 2.5, None, None)),
        ("pct_change_1y > 10", ("pct_change", 12, ">", 10.0, None, None)),
        ("level ≥ 1,350.5", ("level", None, ">=", 1350.5, None, None)),
        ("value =< 3", ("level", None, "<=", 3.0, None, None)),
        ("close > 1_000 for 2 months", ("level", None, ">", 1000.0, 2, "month")),
        ("CLOSE < 1350 FOR 1 Week", ("level", None, "<", 1350.0, 1, "week")),
        ("close>-3", ("level", None, ">", -3.0, None, None)),
        ("change_12m<=+0.25 for 3 obs", ("change", 12, "<=", 0.25, 3, "obs")),
        ("z ≤ -2 for 10 observations", ("z", None, "<=", -2.0, 10, "obs")),
    ],
)
def test_parse_valid(text, expected):
    r = parse_rule(text)
    assert (r.field, r.months, r.op, r.threshold, r.window, r.unit) == expected
    assert r.text == text.strip()


# --------------------------------------------------------------------------- 파서: 오류
@pytest.mark.parametrize(
    "text, reason",
    [
        ("", "빈 규칙"),
        (None, "빈 규칙"),
        ("close 1350", "비교 연산자"),
        ("close == 1350", "허용되지 않음"),
        ("close = 1350", "허용되지 않음"),
        ("close != 1350", "허용되지 않음"),
        ("close < abc", "숫자가 필요"),
        ("close < 1,35", "숫자 뒤에는"),
        ("close < 1350 for 0 days", "1 이상"),
        ("close < 1350 for -2 days", "1 이상"),
        ("close < 1350 for 5 years", "기간 단위"),
        ("close < 1350 during 5 days", "숫자 뒤에는"),
        ("close < 1350 for days", "for <N> <단위>"),
        ("price < 1350", "알 수 없는 필드"),
        ("change < 1", "알 수 없는 필드"),
        ("change_0m < 1", "1 이상"),
        ("change_3d < 1", "알 수 없는 필드"),
        ("1350 > close", "필드 이름"),
    ],
)
def test_parse_errors_are_clear(text, reason):
    with pytest.raises(RuleSyntaxError) as ei:
        parse_rule(text, where="가설 H-1 falsification[0]")
    msg = str(ei.value)
    assert reason in msg
    assert "가설 H-1 falsification[0]" in msg
    assert "문법:" in msg
    assert isinstance(ei.value, ConfigError)  # CLI 종료 코드 2


def test_describe_round_trip():
    assert parse_rule("change_3m <= -0.5").describe() == "change_3m <= -0.5"
    assert parse_rule("close < 1,350 for 5 days").describe() == "level < 1350 for 5 obs"


# --------------------------------------------------------------------------- 평가
def panel(data):
    return MacroPanel(macro_frame(data), ASOF, repo_rules(), 10, 1.0)


def usd(last_values, n=300):
    vals = np.concatenate([np.full(n - len(last_values), 1400.0), last_values])
    return series(bdays(n), vals)


def ev(p, metric, text) -> tuple:
    r = evaluate_rule(p, metric, parse_rule(text))
    return r.triggered, r


def test_strict_and_inclusive_boundaries():
    p = panel({"usdkrw": usd([1350.0])})
    assert ev(p, "usdkrw", "close < 1350")[0] is False
    assert ev(p, "usdkrw", "close <= 1350")[0] is True
    assert ev(p, "usdkrw", "close > 1350")[0] is False
    assert ev(p, "usdkrw", "close >= 1350")[0] is True


def test_for_n_days_requires_all_recent_observations():
    p = panel({"usdkrw": usd([1349, 1349, 1349, 1349, 1349])})
    trig, r = ev(p, "usdkrw", "close < 1350 for 5 days")
    assert trig is True and "5/5" in r.reason
    p = panel({"usdkrw": usd([1349, 1350, 1349, 1349, 1349])})
    trig, r = ev(p, "usdkrw", "close < 1350 for 5 days")
    assert trig is False and "4/5" in r.reason
    assert ev(p, "usdkrw", "close < 1350 for 3 days")[0] is True


def test_for_n_days_with_too_few_observations_is_unknown():
    p = panel({"usdkrw": series(bdays(4), [1300.0] * 4)})
    trig, r = ev(p, "usdkrw", "close < 1350 for 5 days")
    assert trig is None and "4개 < 5" in r.reason


def test_for_n_days_on_monthly_metric_is_unknown():
    p = panel({"kr_cpi_yoy": series(month_ends(24), np.arange(24.0))})
    trig, r = ev(p, "kr_cpi_yoy", "close > 1 for 5 days")
    assert trig is None and "일별" in r.reason


def test_for_n_months_samples_period_ends():
    idx = pd.bdate_range("2026-09-01", ASOF)
    vals = np.full(len(idx), 1300.0)
    vals[(idx.day == 15)] = 1500.0  # 월중 일시 상회는 월말 표본에 안 잡힘
    p = panel({"usdkrw": series(idx, vals)})
    assert ev(p, "usdkrw", "close < 1350 for 3 months")[0] is True
    assert ev(p, "usdkrw", "close < 1350 for 4 months")[0] is None  # 표본 3개 < 4


def test_change_rule_spec_example():
    # 한미 금리차 = fed_funds − bok_base_rate (월말), 3개월 −0.5%p 이하면 반증
    idx = month_ends(6)
    fed = series(idx, [4.0, 4.0, 4.0, 4.0, 3.75, 3.5])
    bok = series(idx, [3.0] * 6)
    p = panel({"fed_funds": fed, "bok_base_rate": bok})
    trig, r = ev(p, "us_kr_rate_gap", "change_3m <= -0.5")
    assert trig is True and r.value == pytest.approx(-0.5)  # 평가한 필드 값 (3개월 변화)
    assert ev(p, "us_kr_rate_gap", "change_3m < -0.5")[0] is False  # −0.5 경계 (엄격)


def test_pct_change_rule():
    idx = month_ends(3)
    p = panel({"copper": series(idx, [100.0, 100.0, 95.0])})
    assert ev(p, "copper", "pct_change_1m <= -5")[0] is True
    assert ev(p, "copper", "pct_change_1m < -5")[0] is False


def test_missing_metric_and_short_history_z_are_unknown():
    p = panel({"usdkrw": usd([1300.0], n=100)})
    trig, r = ev(p, "dxy", "close > 1")
    assert trig is None and r.reason == "지표 결측"
    trig, r = ev(p, "usdkrw", "z > 1")
    assert trig is None and "이력 부족" in r.reason


def test_rule_is_frozen_dataclass():
    r = parse_rule("z >= 2")
    assert isinstance(r, Rule)
    with pytest.raises(AttributeError):
        r.op = "<"  # type: ignore[misc]


def test_rule_is_not_evaluated_on_an_older_value_when_latest_change_is_missing():
    # 10월 값이 빠진 월간 지표: 11월 1개월 변화는 계산 불가 → 9월 변화로 판정하지 않는다
    idx = month_ends(12).delete(-2)
    vals = np.arange(11.0) * -1
    p = panel({"exports_yoy": series(idx, vals)})
    trig, r = ev(p, "exports_yoy", "change_1m <= -0.5")
    assert trig is None and "최신 관측" in r.reason
