"""OpenDART 어댑터 — 녹화 응답(익명화) 기반. 재무 정규화·비교기·PIT·공시 분류·키 마스킹."""

from __future__ import annotations

import json
from datetime import date

import pandas as pd
import pytest

from anvil_hammer.config import FetchConfig
from anvil_hammer.data import dart
from anvil_hammer.data.base import FallbackChain
from anvil_hammer.data.pit import point_in_time
from anvil_hammer.data.registry import CachedSnapshot
from anvil_hammer.data.schemas import FUNDAMENTALS, validate
from anvil_hammer.errors import DataSourceError, MissingCredentialError
from fakes import FakeSession, all_raw_names, corp_zip, fixture_json, make_env, ok

ASOF = date(2026, 11, 30)
KEY = "DartTestKey0123456789abcdef0123456789abcd"
NODATA = fixture_json("dart/status_013.json")


def annual(rcept_no=None, corp=None):
    obj = fixture_json("dart/fs_annual_2025.json")
    for it in obj["list"]:
        if rcept_no:
            it["rcept_no"] = rcept_no
        if corp:
            it["corp_code"] = corp
    return obj


def dart_handler(url, params, headers):
    assert params.get("crtfc_key") == KEY
    ep = url.rsplit("/", 1)[-1]
    if ep == "corpCode.xml":
        return ok(corp_zip())
    if ep == "fnlttSinglAcntAll.json":
        k = (params["corp_code"], params["bsns_year"], params["reprt_code"], params["fs_div"])
        if k == ("00000001", "2025", "11011", "CFS"):
            return ok(annual())
        if k == ("00000001", "2026", "11014", "CFS"):
            return ok(fixture_json("dart/fs_q3_2026.json"))
        if k == ("00000002", "2025", "11011", "OFS"):  # 연결재무제표 없는 회사 → 별도
            return ok(annual("20260320000111", "00000002"))
        return ok(NODATA)
    if ep == "list.json":
        if params["bgn_de"] != "20261101":
            return ok(NODATA)
        return ok(fixture_json(f"dart/list_{params['pblntf_ty']}.json"))
    if ep in ("tsstkAqDecsn.json", "piicDecsn.json"):
        return ok(fixture_json(f"dart/{ep}"))
    raise AssertionError(ep)


@pytest.fixture
def keyed(monkeypatch):
    monkeypatch.setenv("DART_API_KEY", KEY)


@pytest.fixture
def session():
    return FakeSession([("opendart.fss.or.kr", dart_handler)])


def env_for(tmp_path, session, **kw):
    cfg = FetchConfig(
        fundamentals_years=6, include_quarterly=True, corp_actions_lookback_months=2, **kw
    )
    return make_env(tmp_path, session, fetch=cfg)


def test_corp_codes_listed_only(tmp_path, session, keyed):
    codes = dart.DartApi(env_for(tmp_path, session)).corp_codes(ASOF)
    assert codes["ticker"].tolist() == ["000010", "000020"]


def test_normalize_annual_with_comparatives():
    rows = dart.normalize_statement(annual()["list"], "000010", "00000001", 2025, "11011", "CFS")
    df = dart.fundamentals_frame(rows).set_index("fiscal_year")
    assert df.index.tolist() == [2023, 2024, 2025]
    assert (df["rcept_dt"] == pd.Timestamp("2026-03-10")).all()  # 비교기도 그 보고서 접수일
    assert df["basis"].tolist() == ["comparative", "comparative", "own"]
    r = df.loc[2025]
    assert r["revenue"] == 333605938000000
    assert r["net_income"] == 44260956000000  # 지배기업 소유주 귀속
    assert r["net_income_total"] == 45206805000000
    assert r["equity"] == 424313255000000
    assert r["capex"] == 47522179000000 and r["dividends_paid"] == 9897183000000
    # 이자부 부채 = 단기차입금(표준계정 미사용) + 유동성장기부채 + 사채 + 장기차입금
    assert r["total_debt"] == 17574980000000 + 1177508000000 + 7134000000 + 6479517000000
    assert r["interest_expense"] == 469730000000 and r["interest_expense_src"] == "cf_paid"
    assert pd.isna(r["dep_amort"])  # 현금흐름표에 감가상각비가 따로 없음


def test_normalize_quarter_uses_ytd():
    rows = dart.normalize_statement(
        fixture_json("dart/fs_q3_2026.json")["list"], "000010", "c", 2026, "11014", "CFS"
    )
    assert len(rows) == 1 and rows[0]["fiscal_q"] == 3
    assert rows[0]["revenue"] == 500626123000000  # thstrm_add_amount (누적)
    assert rows[0]["ocf"] == 243942116000000  # 현금흐름표는 thstrm_amount 가 이미 누적


@pytest.mark.parametrize(
    ("asof", "plan"),
    [
        (date(2026, 11, 30), [(2025, "11011"), (2022, "11011"), (2026, "11014"), (2025, "11014")]),
        (date(2026, 3, 31), [(2025, "11011"), (2022, "11011"), (2025, "11014"), (2024, "11014")]),
        (date(2026, 2, 27), [(2024, "11011"), (2021, "11011"), (2025, "11014"), (2024, "11014")]),
        (date(2026, 8, 31), [(2025, "11011"), (2022, "11011"), (2026, "11012"), (2025, "11012")]),
    ],
)
def test_report_plan(asof, plan):
    assert dart.report_plan(asof, 6, True) == plan


def test_fundamentals_fetch(tmp_path, session, keyed):
    env = env_for(tmp_path, session)
    df = dart.DartFundamentals(env).fetch(ASOF, tickers=["000010", "000020", "000015"])
    assert sorted(set(df["ticker"])) == ["000010", "000020"]
    assert df.loc[df["ticker"] == "000020", "fs_div"].unique().tolist() == ["OFS"]
    assert set(df.loc[df["ticker"] == "000010", "fiscal_q"]) == {3, 4}
    notes = " ".join(df.attrs["notes"])
    assert "고유번호 없는 종목 1개" in notes
    # 키는 쿼리로만 전달되고 raw 파일 이름·내용에 없다
    names = all_raw_names(tmp_path / "raw")
    assert any(n.endswith("fs_00000001_2025_11011_CFS.json") for n in names)
    assert all(KEY not in n for n in names)
    assert all(
        KEY.encode() not in p.read_bytes() for p in (tmp_path / "raw").rglob("*") if p.is_file()
    )


def test_latest_annual_missing_fetches_previous_year(tmp_path, keyed):
    def handler(url, params, headers):
        if url.endswith("fnlttSinglAcntAll.json") and params["bsns_year"] == "2024":
            return ok(annual("20250310000001"))
        return (
            dart_handler(url, params, headers)
            if not url.endswith("fnlttSinglAcntAll.json")
            else ok(NODATA)
        )

    s = FakeSession([("opendart", handler)])
    df = dart.DartFundamentals(env_for(tmp_path, s)).fetch(ASOF, tickers=["000010"])
    years = [
        c["params"]["bsns_year"] for c in s.calls if c["url"].endswith("fnlttSinglAcntAll.json")
    ]
    assert "2024" in years
    assert df["rcept_dt"].unique().tolist() == [pd.Timestamp("2025-03-10")]


def test_fatal_status_stops_immediately(tmp_path, keyed):
    s = FakeSession(
        [("corpCode", ok(corp_zip())), ("opendart", ok(fixture_json("dart/status_010.json")))]
    )
    with pytest.raises(dart.DartFatal, match="status 010"):
        dart.DartFundamentals(env_for(tmp_path, s)).fetch(ASOF)
    # 종목당 첫 호출에서 멈춘다 (병렬 작업자가 이미 보낸 호출만 있을 수 있음): 계획 4건 × 2종목 = 8 보다 적다
    assert sum("fnlttSinglAcntAll" in c["url"] for c in s.calls) <= 2


def test_missing_key(tmp_path, session):
    with pytest.raises(MissingCredentialError, match="DART_API_KEY"):
        dart.DartFundamentals(env_for(tmp_path, session)).fetch(ASOF)
    assert session.calls == []


def test_amendment_history_and_point_in_time(tmp_path, keyed):
    """10월 호에 원본, 11월 호에 정정본이 오면 병합 결과에서 PIT 가 asof 별로 맞는 판을 고른다."""
    original = dart.fundamentals_frame(
        dart.normalize_statement(
            annual("20260310002820")["list"], "000010", "c", 2025, "11011", "CFS"
        )
    )
    amended_items = annual("20261105000999")["list"]
    for it in amended_items:
        if it["account_id"] == "ifrs-full_Revenue":
            it["thstrm_amount"] = "330000000000000"
    amended = dart.fundamentals_frame(
        dart.normalize_statement(amended_items, "000010", "c", 2025, "11011", "CFS")
    )
    merged = pd.concat([original, amended], ignore_index=True)
    fy25 = lambda asof: point_in_time(merged, asof).query("fiscal_year == 2025").iloc[0]  # noqa: E731
    assert fy25(date(2026, 10, 31))["revenue"] == 333605938000000  # 정정 전
    assert fy25(date(2026, 11, 30))["revenue"] == 330000000000000  # 정정 후
    assert point_in_time(merged, date(2026, 3, 9)).empty  # 접수 전에는 아무것도 모름


def test_same_day_reports_covering_same_period_keep_own():
    """같은 날 2023·2025 사업보고서가 접수되면 2023년이 두 번 나온다 → 2023 보고서(own) 1행만 남긴다."""
    newer = annual("20261001000609")["list"]
    older = annual("20261001000604")["list"]
    for it in older:
        if it["account_id"] == "ifrs-full_Revenue":
            it["thstrm_amount"] = "111"
    rows = dart.normalize_statement(
        newer, "000010", "c", 2025, "11011", "CFS"
    ) + dart.normalize_statement(older, "000010", "c", 2023, "11011", "CFS")
    df = dart.fundamentals_frame(rows)
    validate(df, FUNDAMENTALS)  # 기본키 중복 없음
    fy23 = df[df["fiscal_year"] == 2023]
    assert len(fy23) == 1
    assert fy23.iloc[0]["basis"] == "own" and fy23.iloc[0]["rcept_no"] == "20261001000604"
    assert fy23.iloc[0]["revenue"] == 111
    assert df.equals(dart.fundamentals_frame(list(reversed(rows))))  # 입력 순서와 무관


def test_classify():
    assert dart.classify("주요사항보고서(자기주식취득결정)") == ("buyback", False)
    assert dart.classify("[기재정정]주식소각결정") == ("cancel", True)
    assert dart.classify("기업가치제고계획(자율공시)   (2026)") == ("value_up", False)
    assert dart.classify("자기주식취득결정(자회사의 주요경영사항)") == (None, False)
    assert dart.classify("현금ㆍ현물배당결정") == ("dividend", False)
    assert dart.classify("주요사항보고서(전환사채권발행결정)") == (None, False)


def test_month_windows():
    assert dart.month_windows(date(2026, 11, 30), 2) == [
        (date(2026, 10, 1), date(2026, 10, 31)),
        (date(2026, 11, 1), date(2026, 11, 30)),
    ]


def test_disclosures(tmp_path, session, keyed):
    df = dart.DartDisclosures(env_for(tmp_path, session)).fetch(ASOF)
    cats = dict(zip(df["rcept_no"], df["category"], strict=True))
    assert cats["20261125800300"] == "value_up"
    assert "20261130009999" not in cats  # 비상장(E) 제외
    assert "20261130001711" not in cats  # 코넥스(N) 제외
    assert df.loc[df["rcept_no"] == "20261128600200", "is_amendment"].item()


def test_corp_actions(tmp_path, session, keyed):
    df = dart.DartCorpActions(env_for(tmp_path, session)).fetch(ASOF).set_index(["ticker", "type"])
    bb = df.loc[("900010", "buyback")]
    assert (bb["shares"], bb["amount"]) == (757575.0, 2000000000.0)
    iss = df.loc[("900020", "issue")]
    assert (iss["shares"], iss["amount"]) == (16464288.0, 38032505280.0)
    assert ("900030", "issue") not in df.index  # 정정공시는 사건에서 제외
    assert pd.isna(df.loc[("900050", "cancel"), "amount"])
    assert ("900060", "split") in df.index  # 무상증자 → split
    assert pd.isna(df.loc[("900010", "dividend"), "amount"])  # 배당 결정은 금액 결측
    assert df.loc[("900010", "dividend"), "date"] == pd.Timestamp("2026-10-29")


def test_cached_snapshot_fallback_drops_future_rows(tmp_path, keyed):
    env = env_for(tmp_path, FakeSession([("", DataSourceError("dart", "down"))]))
    rows = dart.normalize_statement(annual()["list"], "000010", "c", 2025, "11011", "CFS")
    rows += dart.normalize_statement(
        fixture_json("dart/fs_q3_2026.json")["list"], "000010", "c", 2026, "11014", "CFS"
    )
    env.cache.put("fundamentals", date(2026, 10, 30), dart.fundamentals_frame(rows))
    chain = FallbackChain(
        "fundamentals", [dart.DartFundamentals(env), CachedSnapshot(env, "fundamentals")]
    )
    res = chain.fetch(date(2026, 11, 10))
    assert res.source == "cache" and res.used_fallback
    assert res.data["rcept_dt"].max() == pd.Timestamp("2026-03-10")  # 2026-11-16 접수분은 버림
    assert "직전 캐시(2026-10-30)" in res.data.attrs["notes"][0]


def test_failure_guard():
    dart._failure_guard("dart", ["x"] * 5, 10)
    with pytest.raises(DataSourceError, match="6/10"):
        dart._failure_guard("dart", ["x"] * 6, 10)


def test_fixtures_contain_no_keys():
    from fakes import FIXTURES

    for p in FIXTURES.rglob("*"):
        if p.is_file():
            text = p.read_bytes()
            assert b"crtfc_key=" not in text and b"api_key=" not in text
            json.dumps  # noqa: B018


def test_debt_missing_vs_debt_free():
    assets = {
        "sj_div": "BS",
        "account_id": "ifrs-full_Assets",
        "account_nm": "자산총계",
        "thstrm_amount": "100",
        "frmtrm_amount": "",
    }
    loan = {
        "sj_div": "BS",
        "account_id": "ifrs-full_ShorttermBorrowings",
        "account_nm": "단기차입금",
        "thstrm_amount": "10",
        "frmtrm_amount": "",
    }
    assert dart._debt([assets, loan], "thstrm") == 10
    assert pd.isna(dart._debt([assets, loan], "frmtrm"))  # 전기 BS 값이 없음 → 부채도 결측
    assert dart._debt([assets], "thstrm") == 0.0  # 차입금 행 자체가 없음 → 무차입
    assert pd.isna(
        dart._debt([assets, {**loan, "thstrm_amount": ""}], "thstrm")
    )  # 행은 있는데 값이 빔


def test_combined_dep_amort_is_not_double_counted():
    items = [
        {
            "sj_div": "IS",
            "account_id": "ifrs-full_Revenue",
            "account_nm": "매출액",
            "thstrm_amount": "1000",
            "rcept_no": "20260310000001",
        },
        {
            "sj_div": "CF",
            "account_id": "ifrs-full_AdjustmentsForDepreciationAndAmortisationExpense",
            "account_nm": "감가상각비와무형자산상각비",
            "thstrm_amount": "100",
        },
        {
            "sj_div": "CF",
            "account_id": "ifrs-full_AdjustmentsForAmortisationExpense",
            "account_nm": "무형자산상각비",
            "thstrm_amount": "20",
        },
    ]
    row = dart.normalize_statement(items, "000010", "c", 2025, "11013", "CFS")[0]
    assert row["dep_amort"] == 100
    split = [
        items[0],
        {
            **items[1],
            "account_id": "ifrs-full_AdjustmentsForDepreciationExpense",
            "account_nm": "감가상각비",
            "thstrm_amount": "80",
        },
        items[2],
    ]
    assert (
        dart.normalize_statement(split, "000010", "c", 2025, "11013", "CFS")[0]["dep_amort"] == 100
    )


def test_older_annual_missing_steps_forward_one_year(tmp_path, keyed):
    """금융업처럼 과거(FY2022) 사업보고서가 비면 FY2023 보고서로 2021~2023 을 채운다 (P2 실데이터)."""

    def handler(url, params, headers):
        if url.endswith("fnlttSinglAcntAll.json") and params["reprt_code"] == "11011":
            if params["bsns_year"] == "2025" and params["fs_div"] == "CFS":
                return ok(annual("20260310000001"))
            if params["bsns_year"] == "2023" and params["fs_div"] == "CFS":
                return ok(annual("20240312000001"))
            return ok(NODATA)
        return dart_handler(url, params, headers)

    s = FakeSession([("opendart", handler)])
    df = dart.DartFundamentals(env_for(tmp_path, s)).fetch(ASOF, tickers=["000010"])
    years = [
        (c["params"]["bsns_year"], c["params"]["fs_div"])
        for c in s.calls
        if c["url"].endswith("fnlttSinglAcntAll.json") and c["params"]["reprt_code"] == "11011"
    ]
    assert years == [
        ("2025", "CFS"),
        ("2022", "CFS"),
        ("2022", "OFS"),
        ("2023", "CFS"),
    ]  # 한 해만 앞으로 (2024 보고서는 2023·2025 로 이미 덮임)
    annual_rows = df[df["fiscal_q"] == 4]
    assert sorted(annual_rows["fiscal_year"].unique()) == [2021, 2022, 2023, 2024, 2025]


def test_owners_equity_mistagged_as_paid_in_capital_uses_total():
    """'납입자본' 행에 소유주지분 태그가 붙고 자본총계는 표준계정 미사용인 실제 사례."""
    items = [
        {"sj_div": "BS", "account_id": "ifrs-full_EquityAttributableToOwnersOfParent",
         "account_nm": "납입자본", "thstrm_amount": "117012205000", "rcept_no": "20230320000001"},
        {"sj_div": "BS", "account_id": "ifrs-full_IssuedCapital", "account_nm": "자본금",
         "thstrm_amount": "117012205000", "rcept_no": "20230320000001"},
        {"sj_div": "BS", "account_id": "-표준계정코드 미사용-", "account_nm": "자본총계",
         "thstrm_amount": "6367230872000", "rcept_no": "20230320000001"},
    ]  # fmt: skip
    rows = dart.normalize_statement(items, "000010", "00000001", 2022, "11014", "CFS")
    assert rows[0]["equity"] == 6367230872000.0
    # 정상 태그(소유주지분 ≠ 자본금)면 소유주지분을 그대로 쓴다
    items[0]["thstrm_amount"] = "5000000000000"
    rows = dart.normalize_statement(items, "000010", "00000001", 2022, "11014", "CFS")
    assert rows[0]["equity"] == 5000000000000.0
