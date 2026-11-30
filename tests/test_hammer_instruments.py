"""수단 선별 (§5.7) — 키워드·제외어·배율 일치, 필터 경계, 정렬, ETN·레버리지 표시, 결정성."""

from __future__ import annotations

import pandas as pd
import pytest

from anvil_hammer.config import Instruments, load_config
from anvil_hammer.hammer import instruments as inst
from hammer_data import REPO, etp_frame, etp_row, sample_etp

CFG = load_config(REPO).instruments


def screen(df, cap=0.05, cfg=CFG):
    return inst.screen(df, cfg, 8, cap)


def row_of(c, ticker):
    return c[c["ticker"] == ticker].iloc[0]


def test_keyword_exclusion_and_leverage_filters():
    c = screen(sample_etp())
    k = c[c["theme"] == "kospi_beta"]
    assert "100003" not in set(k["ticker"])  # 커버드콜 제외어
    assert set(k["leverage"]) == {1, -1, 2, -2}
    crude = c[c["theme"] == "crude"]
    assert list(crude["ticker"]) == ["300001"]  # WTI 인버스 ETN (테마 배율 1, −1)


def test_whitespace_and_case_normalisation():
    df = etp_frame([etp_row("1", "X", "kospi200"), etp_row("2", "Y", "코스피200 TR")])
    c = screen(df)
    assert set(c.loc[c["theme"] == "kospi_beta", "ticker"]) == {"1", "2"}


def test_filters_and_inclusive_boundaries():
    rules = CFG.selection_rules
    df = etp_frame(
        [
            etp_row("A", "경계 200", "코스피 200", aum=rules.min_aum_krw, value=rules.min_avg_value_20d_krw, gap=0.01),
            etp_row("B", "순자산 미달", "코스피 200", aum=rules.min_aum_krw - 1),
            etp_row("C", "거래대금 미달", "코스피 200", value=rules.min_avg_value_20d_krw - 1),
            etp_row("D", "괴리 초과", "코스피 200", gap=-0.0101),
            etp_row("E", "순자산 결측", "코스피 200", aum=float("nan")),
        ]
    )  # fmt: skip
    c = screen(df).set_index("ticker")
    assert bool(c.loc["A", "eligible"]) is True
    assert "순자산" in c.loc["B", "fail_reasons"]
    assert "거래대금" in c.loc["C", "fail_reasons"]
    assert "괴리율" in c.loc["D", "fail_reasons"]
    assert c.loc["E", "fail_reasons"] == "순자산 결측"
    assert c.loc["A", "rank"] == 1 and pd.isna(c.loc["B", "rank"])


def test_ranking_prefers_lower_expense_then_liquidity_then_ticker():
    df = etp_frame(
        [
            etp_row("C", "c 200", "코스피 200", value=5e11, expense=0.0015),
            etp_row("B", "b 200", "코스피 200", value=9e11),  # 총보수 결측 → 뒤
            etp_row("A", "a 200", "코스피 200", value=5e11, expense=0.0015),  # C 와 동률 → 코드순
            etp_row("D", "d 200", "코스피 200", value=1e11, expense=0.0005),
        ]
    )
    c = screen(df)
    k = c[(c["theme"] == "kospi_beta") & (c["leverage"] == 1)]
    assert list(k["ticker"]) == ["D", "A", "C", "B"]
    assert list(k["rank"]) == [1, 2, 3, 4]


def test_rank_is_per_theme_and_leverage():
    c = screen(sample_etp())
    k = c[(c["theme"] == "kospi_beta") & c["eligible"]]
    firsts = k[k["rank"] == 1].set_index("leverage")["ticker"].to_dict()
    assert firsts == {1: "100001", -1: "100004", 2: "100005", -2: "100006"}


def test_etn_and_leverage_warnings():
    c = screen(sample_etp())
    etn = row_of(c, "300001")
    assert etn["issuer"] == "신한" and etn["maturity"] is None
    assert "ETN 발행사(신한)" in etn["warnings"] and "만기 —" in etn["warnings"]
    assert etn["max_holding_weeks"] == 8 and "변동성 손실" in etn["warnings"]
    lev2 = row_of(c, "100005")
    assert "±2배 수단 합산 상한 5%" in lev2["warnings"] and bool(lev2["preset_allowed"])
    plain = row_of(c, "100001")
    assert plain["warnings"] == "" and pd.isna(plain["max_holding_weeks"])


def test_conservative_preset_disallows_double_leverage():
    c = screen(sample_etp(), cap=0.0)
    assert not bool(row_of(c, "100005")["preset_allowed"])
    assert "비중 0" in row_of(c, "100005")["warnings"]
    picks = inst.for_thesis(c, ["kospi_beta"], "long", top=10)
    assert all(abs(p.leverage) == 1 for p in picks)


def test_gap_limit_by_underlying_market():
    """괴리율 상한은 테마가 아니라 상품별 기초자산(국내 1%, 해외 2%)으로 정한다."""
    rules = CFG.selection_rules
    assert (rules.max_abs_tracking_gap_domestic, rules.max_abs_tracking_gap_overseas) == (
        0.01,
        0.02,
    )
    df = etp_frame(
        [
            etp_row("D1", "국내 200", "코스피 200", gap=0.015),  # 국내 1.5% > 1%
            etp_row("O1", "미국 S&P500", "S&P 500", gap=0.019),  # 해외 1.9% ≤ 2%
            etp_row("O2", "미국 나스닥100", "NASDAQ 100", gap=0.0201),  # 해외 2.01% > 2%
            etp_row("F1", "미국달러선물", "미국달러선물지수", gap=0.015),  # 이름에 '미국' 이 있어도 국내 선물
        ]
    )  # fmt: skip
    c = screen(df).set_index("ticker")
    assert c.loc["D1", "underlying_market"] == "국내" and not bool(c.loc["D1", "eligible"])
    assert c.loc["O1", "underlying_market"] == "해외" and c.loc["O1", "tracking_gap_limit"] == 0.02
    assert bool(c.loc["O1", "eligible"]) and not bool(c.loc["O2", "eligible"])
    assert "괴리율" in c.loc["O2", "fail_reasons"]
    assert c.loc["F1", "underlying_market"] == "국내" and not bool(c.loc["F1", "eligible"])


def test_underlying_market_classification():
    r = CFG.selection_rules
    f = inst.underlying_market
    assert f("KRX 반도체", "KODEX 반도체", r) == "국내"
    assert f("S&P 500 Total Return Index", "삼성 S&P500 TR ETN", r) == "해외"
    assert f("미국달러선물지수", "KIWOOM 미국달러선물", r) == "국내"
    assert f("S&P GSCI Crude Oil Index ER", "KODEX WTI원유선물(H)", r) == "해외"
    assert (
        f("KAP 국고채 10년 지수(TR)", "PLUS 국고채10년액티브", r) == "국내"
    )  # PLUS 의 'US' 는 해외 아님
    assert f(None, "TIGER 일본엔선물", r) == "국내"  # 엔선물은 KRX 상장 선물


def test_three_x_names_are_flagged():
    df = etp_frame(
        [
            etp_row(
                "9",
                "메리츠 3X 레버리지 국채30년 ETN",
                "KAP 3X 레버리지 국채 30년 TR 지수",
                leverage=2,
                type_="ETN",
                issuer="메리츠",
            )
        ]
    )
    cfg = Instruments.model_validate(
        {"themes": {"d": {"underlying_keywords": ["국채 30년"], "leverage": [2]}}}
    )
    assert "3배" in row_of(screen(df, cfg=cfg), "9")["warnings"]


def test_for_thesis_direction_and_one_x_first():
    c = screen(sample_etp())
    longs = inst.for_thesis(c, ["kospi_beta"], "long")
    assert [p.ticker for p in longs] == ["100001", "100002", "100005"]
    shorts = inst.for_thesis(c, ["kospi_beta"], "short")
    assert [p.leverage for p in shorts] == [-1, -2]
    assert inst.for_thesis(c, ["usdkrw"], "short") == []  # 인버스 거래대금 미달
    assert inst.for_thesis(c, ["no_such_theme"], "long") == []


def test_empty_or_missing_master():
    for df in (None, etp_frame([etp_row("1", "x", "y")]).iloc[0:0]):
        c = screen(df)
        assert c.empty and list(c.columns) == inst.CANDIDATE_COLUMNS
    assert inst.theme_summary(screen(None), ["gold"]) == {"gold": {"matched": 0, "eligible": 0}}


def test_deterministic_under_input_order():
    df = sample_etp()
    a = screen(df)
    b = screen(df.iloc[::-1].reset_index(drop=True))
    pd.testing.assert_frame_equal(a, b)


@pytest.mark.parametrize("theme", sorted(CFG.themes))
def test_config_themes_have_no_hardcoded_tickers(theme):
    t = CFG.themes[theme]
    for kw in t.underlying_keywords + t.exclude_keywords:
        assert not kw.strip().isdigit() or len(kw.strip()) != 6


def test_missing_or_nan_issuer_column_is_safe():
    df = sample_etp()
    df.loc[df["ticker"] == "300001", "issuer"] = float("nan")
    assert "발행사(—)" in row_of(screen(df), "300001")["warnings"]
    c = screen(df.drop(columns=["issuer"]))
    assert row_of(c, "300001")["issuer"] is None


def test_coverage_notes_when_underlying_missing():
    df = sample_etp()
    df["underlying"] = None
    notes = inst.coverage_notes(df)
    assert any("기초지수(underlying)가 없음" in n for n in notes)
    assert inst.coverage_notes(sample_etp()) == []
    assert any("ETN 이 없음" in n for n in inst.coverage_notes(df[df["type"] == "ETF"]))
